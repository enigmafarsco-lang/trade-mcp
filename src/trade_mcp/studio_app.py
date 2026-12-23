"""All-Weather V5 Live Trading Studio Backend (zero third-party dependencies).

Serves a real-time web Studio UI showing:
  - Gold (XAUUSD_i) MT5 Demo live balance, open tickets, orders, and session profit/loss,
  - All 21 non-Gold symbols live V5 paper trading & tick recording status,
  - Click-to-inspect live tick price charts (rebuilt directly from logs/s1_ticks_*.jsonl),
  - Clean time-window profit/loss breakdown (Last 5 Hours, Morning, Afternoon, Yesterday),
  - Live chronological order/trade feed + built-in 1-click Preflight / Start / Stop controls
    and real-time terminal log viewer (disabled automatically in read-only mode).
"""

from __future__ import annotations

import atexit
import contextlib
import hashlib
import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from trade_mcp.multi_symbol_aw_v4 import (
    DEFAULT_GOLD_MODEL,
    DEFAULT_WAVE_MODEL,
    GOLD_MODEL_CHOICES,
    WAVE_MODEL_CHOICES,
    WAVE_MODEL_LABELS,
    normalize_gold_model,
    normalize_wave_model,
)

from trade_mcp.market_time import CHART_TIME, parse_timestamp
from trade_mcp import paper_closes
from trade_mcp.gold_broker_day import BrokerDayHistory
from trade_mcp.studio_journal import ExcursionIndex, TradeJournal
from trade_mcp.worker_lock import LIVE_WORKERS, READY_PREFIX, worker_running, worker_session

WEB_DIR = Path(__file__).with_name("web")
STUDIO_VERSION = "v5.16-studio-ledgers"

def studio_build_label(root: Path) -> str:
    """Short git SHA of the checkout serving this Studio.

    Falls back to the committed `.studio-build` marker (so non-git live copies
    like ~/trade-mcp-live still show exactly which build they run), then STUDIO_VERSION.
    """
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=2.0,
        )
        sha = (out.stdout or "").strip()
        if out.returncode == 0 and sha:
            return sha
    except Exception:
        pass
    try:
        marker = (Path(root) / ".studio-build").read_text(encoding="utf-8").strip()
        if marker:
            return marker
    except OSError:
        pass
    return STUDIO_VERSION

TICK_ARCHIVE_RE = re.compile(r"^s1_ticks_(.+?)_(\d{8})\.jsonl$")
_math_isfinite = math.isfinite

ALL_STUDIO_SYMBOLS: tuple[tuple[str, str, str], ...] = (
    ("XAUUSD_i", "Gold", "DEMO"),
    ("NAS100_i", "NASDAQ 100", "PROVEN"),
    ("XAGUSD_i", "Silver", "PROVEN"),
    ("US500_i", "S&P 500", "WATCH"),
    ("GER40_i", "DAX 40", "WATCH"),
    ("US30_i", "Dow 30", "WATCH"),
    ("WTI_i", "Crude Oil", "WATCH"),
    ("BITCOIN_i", "Bitcoin", "WATCH"),
    ("ETHEREUM_i", "Ethereum", "WATCH"),
    ("USDJPY_i", "USD / JPY", "WATCH"),
    ("GBPUSD_i", "GBP / USD", "WATCH"),
    ("GBPJPY_i", "GBP / JPY", "WATCH"),
    ("EURJPY_i", "EUR / JPY", "WATCH"),
    # Newly added high-ATR/Spread Alpari gems (running Paper + 1s Tick Recorder alongside existing 13)
    ("AUDJPY_i", "AUD / JPY", "WATCH"),
    ("BRENTF7_i", "Brent Oil Fut", "WATCH"),
    ("CRUDEF7_i", "Crude Oil Fut", "WATCH"),
    ("DJCJPC_i", "Japan Index", "WATCH"),
    ("SOXX ETF CFD_i", "SOXX Semis ETF", "WATCH"),
    ("TQQQUS ETF CFD_i", "TQQQ 3x NASDAQ", "WATCH"),
    ("UPRO ETF CFD_i", "UPRO 3x S&P500", "WATCH"),
    ("MICRON TECH CFD_i", "Micron Tech", "WATCH"),
    ("PALANTIR TECH CFD_i", "Palantir Tech", "WATCH"),
)

# Studio scope (decided 2026-12-11): gold, Brent, Bitcoin, Ethereum.
STUDIO_BRIDGE_SYMBOLS = frozenset({"XAUUSD_i", "BRN_i", "BITCOIN_i", "ETHEREUM_i"})


CHAMPION_ENGINE_SPECS = (
    {"symbol": "XAUUSD_i", "worker": "gold_demo",
     "magic_mother": 770101, "magic_child": 770102,
     "state_subdir": "live_state", "label": "Gold"},
    {"symbol": "BRN_i", "worker": "brent_demo",
     "magic_mother": 770201, "magic_child": 770202,
     "state_subdir": "live_state_brent", "label": "Brent"},
    {"symbol": "BITCOIN_i", "worker": "btc_demo",
     "magic_mother": 770301, "magic_child": 770302,
     "state_subdir": "live_state_btc", "label": "Bitcoin"},
    {"symbol": "ETHEREUM_i", "worker": "eth_demo",
     "magic_mother": 770401, "magic_child": 770402,
     "state_subdir": "live_state_eth", "label": "Ethereum"},
)

CHAMPION_ENGINE_LOGS = {
    "gold_demo": ("XAUUSD_i", "live_state"),
    "brent_demo": ("BRN_i", "live_state_brent"),
    "btc_demo": ("BITCOIN_i", "live_state_btc"),
    "eth_demo": ("ETHEREUM_i", "live_state_eth"),
}


CHAMPION_MODEL_LABEL = "CHAMPION — Baseline + 10 Children"
CHAMPION_SYMBOLS = tuple(spec["symbol"] for spec in CHAMPION_ENGINE_SPECS)
CHAMPION_MAGIC_LABELS = {
    770101: "XAU mother", 770102: "XAU child",
    770201: "BRN mother", 770202: "BRN child",
    770301: "BTC mother", 770302: "BTC child",
    770401: "ETH mother", 770402: "ETH child",
}



CANDLE_TIMEFRAMES: dict[str, int] = {
    "M1": 60,
    "M5": 300,
    "M15": 900,
    "M30": 1800,
    "H1": 3600,
    "H4": 14400,
}


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        x = float(val)
        return x if (x == x and abs(x) != float("inf")) else default
    except (TypeError, ValueError):
        return default


def _account_realized_pnl(account: dict[str, Any]) -> float:
    """Return closed-trade P&L without floating P&L.

    V5 account snapshots expose ``realized_pnl_usd`` explicitly.  Older/foreign
    snapshots may only have ``net_profit_usd``; use that as a fallback, but
    never add floating twice to an equity-inclusive legacy value when a
    dedicated realized field is present.
    """
    if not isinstance(account, dict):
        return 0.0
    if "realized_pnl_usd" in account:
        return _safe_float(account.get("realized_pnl_usd"), 0.0)
    # Legacy snapshots did not always carry a realized field.  Balance minus
    # initial capital is the unambiguous closed-P&L identity when available
    # (works for both the base suite's equity-inclusive net and the wrapper's
    # older realized-only net).  Otherwise retain the historical fallback.
    if "balance_usd" in account and "initial_capital_usd" in account:
        return round(
            _safe_float(account.get("balance_usd"), 0.0)
            - _safe_float(account.get("initial_capital_usd"), 0.0),
            2,
        )
    return _safe_float(account.get("net_profit_usd"), 0.0)


def _strategy_pnl(tr: dict) -> float:
    return round(_safe_float(tr.get("net_pnl_usd", tr.get("pnl_usd"))), 2)


def _unique_strategy_rows(rows: list, symbol: str | None = None) -> list[dict]:
    # The snapshot may repeat the journal's last waves. A second engine closing
    # at the same second/price/P&L is not a duplicate of the first one.
    out, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        sym = symbol or str(row.get("symbol") or "").strip()
        key = (sym, str(row.get("engine")), str(row.get("wave_id")), str(row.get("opened_utc")),
               str(row.get("closed_utc") or row.get("recorded_utc")), str(row.get("side")).upper(),
               _safe_float(row.get("exit_price")), _strategy_pnl(row))
        if sym and key not in seen:
            seen.add(key)
            out.append({**row, "symbol": sym} if symbol else row)
    return out


def _entry_state(*, session: str | None, matched: bool, monitored: bool, updated: str | None,
                 now: float, data: dict, seeded: int | None, radar: str | None) -> dict:
    received = data.get("last_quote_received_ts")
    if not session:
        status = "STOPPED"
    elif not matched:
        status = "AWAITING_REPORT"
    elif not monitored:
        status = "NOT_MONITORED"
    elif not updated or now - (_parse_iso_ts(updated) or 0) > 90:
        status = "REPORT_STALE"
    elif data.get("feed_status") in ("FEED_ERROR", "NO_QUOTE", "WARMUP"):
        status = data["feed_status"]
    elif received and now - _safe_float(received) > 60:
        status = "QUOTE_STALE"
    elif data.get("initial_history_pending"):
        status = "WARMUP"
    elif data.get("ticks_processed") == 0:
        status = "NO_QUOTE"
    elif radar in ("WARMUP", "COOLDOWN", "MARKET_CLOSED", "IN_TRADE"):
        status = radar
    elif data.get("ticks_processed"):
        status = "SCANNING"
    else:
        status = "UNKNOWN"
    if not matched or not monitored:
        data, seeded, received = {}, None, None  # no counters from a different run
    return {"status": status, "ticks_processed": data.get("ticks_processed"),
            "ticks_recorded": data.get("ticks_recorded"), "seeded_m1_bars": seeded,
            "updated_utc": updated, "last_quote_received_ts": received}


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        if not path.is_file():
            return None
        raw = path.read_bytes().decode("utf-8", errors="replace")
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except (OSError, UnicodeDecodeError, ValueError, json.JSONDecodeError):
        return None


def studio_state_fallback_paths(root: Path, filename: str) -> list[Path]:
    """Secondary writable locations used automatically if reports/paper_live/ is corrupted (e.g. NTFS Errno 22)."""
    try:
        root_key = hashlib.sha1(str(root.resolve()).encode("utf-8")).hexdigest()[:10]
    except OSError:
        root_key = hashlib.sha1(str(root).encode("utf-8")).hexdigest()[:10]
    return [
        root / "logs" / "studio_state" / filename,
        Path(tempfile.gettempdir()) / f"trade_mcp_studio_{root_key}" / filename,
    ]


def _write_json_single_target(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.stem}_{os.getpid()}.tmp")
    try:
        try:
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, path)
            return
        except OSError:
            pass
        try:
            path.write_text(text, encoding="utf-8")
            return
        except OSError:
            pass
        with contextlib.suppress(OSError):
            path.unlink()
        if tmp.is_file():
            try:
                tmp.rename(path)
                return
            except OSError:
                pass
        path.write_text(text, encoding="utf-8")
    finally:
        with contextlib.suppress(OSError):
            if tmp.exists():
                tmp.unlink()


_FALLBACK_NOTICE_LOGGED: set[str] = set()


def write_resilient_json(path: Path, payload: dict[str, Any], *, root: Path | None = None) -> Path:
    """Write JSON atomically to `path`, falling back to healthy state directories on NTFS/FUSE OSError."""
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    last_exc: OSError | None = None
    try:
        _write_json_single_target(path, text)
        return path
    except OSError as exc:
        last_exc = exc

    if root is not None:
        for alt in studio_state_fallback_paths(root, path.name):
            try:
                _write_json_single_target(alt, text)
                notice_key = f"{path}->{alt}"
                if notice_key not in _FALLBACK_NOTICE_LOGGED:
                    _FALLBACK_NOTICE_LOGGED.add(notice_key)
                    print(
                        f"[INFO] {path.parent} unavailable ({last_exc}); using fallback state path: {alt}",
                        flush=True,
                    )
                return alt
            except OSError as exc2:
                last_exc = exc2
    assert last_exc is not None
    raise last_exc


def _tail_jsonl(path: Path, max_lines: int = 200, max_bytes: int = 262_144) -> list[dict[str, Any]]:
    """Fast O(1) tail reader for JSONL logs (never reads huge multi-day files into RAM)."""
    if not path.is_file():
        return []
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
                fh.readline()  # discard partial first line
            raw = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    rows: list[dict[str, Any]] = []
    for line in raw.splitlines()[-max_lines:]:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                rows.append(obj)
        except json.JSONDecodeError:
            continue
    return rows


def _parse_iso_ts(val: Any) -> float | None:
    if isinstance(val, (int, float)):
        return float(val) if float(val) > 1_000_000_000 else None
    if not isinstance(val, str) or not val.strip():
        return None
    txt = val.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(txt)
        return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()
    except ValueError:
        return None


def _ledger_utc(row: dict[str, Any]) -> str:
    """Wall-clock receipt for UTC accounting. Engine fields ending in _utc are legacy chart labels."""
    dt = parse_timestamp(row.get("recorded_utc"))
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds") if dt and dt.utcoffset() is not None else ""


def _safe_mtime(path: Path) -> float:
    try:
        return float(path.stat().st_mtime)
    except OSError:
        return 0.0


def _latest_tick_file(logs_dir: Path, symbol: str) -> Path | None:
    safe_sym = "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in symbol)
    try:
        matches = sorted(
            logs_dir.glob(f"s1_ticks_{safe_sym}*.jsonl"),
            key=_safe_mtime,
            reverse=True,
        )
    except OSError:
        return None
    return matches[0] if matches else None


def _all_tick_files(logs_dir: Path, symbol: str, *, max_files: int = 0) -> list[Path]:
    """Return matching tick log files (`max_files=0` returns all sorted chronologically by filename)."""
    safe_sym = "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in symbol)
    pattern = "s1_ticks_XAUUSD*.jsonl" if safe_sym.upper().startswith("XAUUSD") else f"s1_ticks_{safe_sym}*.jsonl"
    try:
        if max_files > 0:
            matches = sorted(logs_dir.glob(pattern), key=_safe_mtime)
            return matches[-max_files:]
        return sorted(logs_dir.glob(pattern))
    except OSError:
        return []


def _symbol_tick_stats(logs_dir: Path, symbol: str, *, now_ts: float) -> dict[str, Any]:
    """Read live tick file freshness, size, last quote, and tiny 24-pt sparkline."""
    p = _latest_tick_file(logs_dir, symbol)
    if p is None:
        return {
            "has_log": False,
            "recording_active": False,
            "file": None,
            "size_kb": 0.0,
            "age_sec": None,
            "last_bid": 0.0,
            "last_ask": 0.0,
            "sparkline": [],
            "vel": 0.0,
            "accel": 0.0,
            "slope_pct_min": 0.0,
        }
    try:
        st = p.stat()
        size_kb = round(st.st_size / 1024.0, 1)
        age_sec = round(max(0.0, now_ts - st.st_mtime), 1)
    except OSError:
        return {
            "has_log": False,
            "recording_active": False,
            "file": p.name,
            "size_kb": 0.0,
            "age_sec": None,
            "last_bid": 0.0,
            "last_ask": 0.0,
            "sparkline": [],
            "vel": 0.0,
            "accel": 0.0,
            "slope_pct_min": 0.0,
        }
    tail = _tail_jsonl(p, max_lines=160, max_bytes=48_000)
    mids: list[float] = []
    ts_list: list[float] = []
    last_bid = 0.0
    last_ask = 0.0
    for row in tail:
        b = _safe_float(row.get("bid"), 0.0)
        a = _safe_float(row.get("ask"), 0.0)
        t = _parse_iso_ts(row.get("ts")) if isinstance(row.get("ts"), str) else _safe_float(row.get("ts"), 0.0)
        if b > 0.0 and a >= b:
            last_bid, last_ask = b, a
            mids.append(0.5 * (b + a))
            ts_list.append(t if t > 0 else float(len(mids)))
    # Board-wide short-window tick velocity / acceleration / slope (from the same tail)
    vel = 0.0
    accel = 0.0
    slope_pct_min = 0.0
    try:
        n = len(mids)
        if n >= 6:
            i0 = max(0, n - 6)
            dt5 = max(1e-9, ts_list[-1] - ts_list[i0])
            v_rec = (mids[-1] - mids[i0]) / dt5
            j0 = max(0, n - 12)
            dt5p = max(1e-9, ts_list[i0] - ts_list[j0])
            v_prev = (mids[i0] - mids[j0]) / dt5p
            mid_dt = max(1e-9, (ts_list[-1] - ts_list[j0]) / 2.0)
            vel = v_rec
            accel = (v_rec - v_prev) / mid_dt
            # OLS slope over the whole tail, normalised %/minute
            xs = list(range(n))
            mean_x = sum(xs) / n
            mean_y = sum(mids) / n
            num = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, mids))
            den = sum((x - mean_x) ** 2 for x in xs)
            if den:
                slope_pct_min = (num / den) * 60.0 / max(1e-12, abs(mean_y)) * 100.0
    except Exception:
        pass
    # Downsample to 24 points for crisp table sparkline
    spark: list[float] = []
    if mids:
        step = max(1, len(mids) // 24)
        spark = [round(mids[i], 5) for i in range(0, len(mids), step)][-24:]
        if spark[-1] != round(mids[-1], 5):
            spark.append(round(mids[-1], 5))
    return {
        "has_log": True,
        "recording_active": bool(mids) and age_sec <= 90.0,
        "file": p.name,
        "size_kb": size_kb,
        "age_sec": age_sec,
        "last_bid": last_bid,
        "last_ask": last_ask,
        "sparkline": spark,
        "vel": vel,
        "accel": accel,
        "slope_pct_min": slope_pct_min,
    }


def _compute_time_buckets(trades: list[dict[str, Any]], *, ref_ts: float | None = None) -> list[dict[str, Any]]:
    """Group closed trades into simple human time windows (Last 5 Hours, Today Morning, Afternoon, Yesterday, Earlier)."""
    parsed: list[tuple[float, float]] = []
    unverified: list[float] = []
    for t in trades:
        pnl = _safe_float(t.get("net_pnl_usd", t.get("pnl_usd", 0.0)), 0.0)
        ts = _parse_iso_ts(_ledger_utc(t))
        if ts is not None:
            parsed.append((ts, pnl))
        else:
            unverified.append(pnl)
    anchor = ref_ts if ref_ts is not None else time.time()
    anchor_dt = datetime.fromtimestamp(anchor, tz=timezone.utc)
    day_str = anchor_dt.strftime("%Y-%m-%d")
    prev_day_str = datetime.fromtimestamp(anchor - 86400.0, tz=timezone.utc).strftime("%Y-%m-%d")

    last_5h = [p for ts, p in parsed if anchor - 5 * 3600.0 <= ts <= anchor]
    morning = [
        p for ts, p in parsed
        if datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d") == day_str
        and datetime.fromtimestamp(ts, tz=timezone.utc).hour < 12
    ]
    afternoon = [
        p for ts, p in parsed
        if datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d") == day_str
        and datetime.fromtimestamp(ts, tz=timezone.utc).hour >= 12
    ]
    prev_day = [
        p for ts, p in parsed
        if datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d") == prev_day_str
    ]
    earlier = [
        p for ts, p in parsed
        if datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d") not in (day_str, prev_day_str)
    ]

    buckets = [
        {"label": "Last 5 Hours", "trades": len(last_5h), "pnl_usd": round(sum(last_5h), 2)},
        {"label": f"Morning ({day_str})", "trades": len(morning), "pnl_usd": round(sum(morning), 2)},
        {"label": f"Afternoon ({day_str})", "trades": len(afternoon), "pnl_usd": round(sum(afternoon), 2)},
        {"label": f"Previous Day ({prev_day_str})", "trades": len(prev_day), "pnl_usd": round(sum(prev_day), 2)},
    ]
    if earlier:
        buckets.append({"label": "Earlier Days", "trades": len(earlier), "pnl_usd": round(sum(earlier), 2)})
    if unverified:
        buckets.append({"label": "UTC unverified", "trades": len(unverified), "pnl_usd": round(sum(unverified), 2)})
    return buckets


CHAMPION_WORKER_DIRS = {"gold_demo": "live_state", "brent_demo": "live_state_brent",
                        "btc_demo": "live_state_btc", "eth_demo": "live_state_eth"}


def autostart_rows(supervisor) -> dict[str, Any]:
    """Per symbol: live on MetaTrader, paper, or not started — and why.

    The engine's own ``LIVE on ... dry_run=...`` line is the ground truth; the
    start metadata only says what was asked for and what is missing. A blank
    reason is never returned: after a Studio reboot the metadata is empty and the
    autostart thread is the thing that will start the engine.
    """
    if supervisor is None:
        return {}
    st = supervisor.status().get("workers") or {}
    root = Path(getattr(supervisor, "root", "."))
    rows = {w: v for w, v in st.items() if w in CHAMPION_WORKER_DIRS}
    for w, row in rows.items():
        log_file = root / "champions-offline" / CHAMPION_WORKER_DIRS[w] / "trader.log"
        live_line = ""
        try:
            tail = log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-400:]
            live_line = next((ln for ln in reversed(tail) if "LIVE on " in ln), "")
        except OSError:
            live_line = ""
        row["mode"] = ("live" if "dry_run=False" in live_line else
                       "paper" if "dry_run=True" in live_line else "not started")
        row["live_line"] = live_line.strip()
        why = list(row.get("needs") or [])
        if row["mode"] == "not started" and not why:
            why.append("the process is not running — the autostart thread starts it "
                       "once the EA answers (boot: [STUDIO][autostart])"
                       if not row.get("running") else
                       "still starting: loading/warming up (or recomputing its "
                       "layout, which is a one-off replay) — it prints 'LIVE on …' "
                       "when it can trade")
        row["needs"] = why
    return rows


class ProcessSupervisor:
    """Optional local worker manager allowing 1-click Preflight / Start / Stop from the Studio UI."""

    def __init__(self, root: Path, *, read_only: bool = False) -> None:
        self.root = root.resolve()
        self.read_only = bool(read_only)
        self._lock = threading.RLock()
        self._procs: dict[str, subprocess.Popen[str]] = {}
        self._logs: dict[str, deque[str]] = {
            "gold_demo": deque(maxlen=250),
            "brent_demo": deque(maxlen=250),
            "btc_demo": deque(maxlen=250),
            "eth_demo": deque(maxlen=250),
            "multi_paper": deque(maxlen=250),
            "preflight": deque(maxlen=120),
        }
        self._meta: dict[str, dict[str, Any]] = {}
        # Report of the engines this Studio started by itself on boot, so the
        # UI can say "started", "waiting for the EA" or "not started: STOP".
        self.autostart: dict[str, Any] = {"state": "idle", "engines": {},
                                          "message": "", "updated_utc": None}
        atexit.register(self.stop_all)

    def _note_autostart(self, *, state: str, message: str = "",
                        engines: dict[str, Any] | None = None) -> None:
        with self._lock:
            self.autostart = {
                "state": state,
                "message": message,
                "engines": engines if engines is not None else self.autostart.get("engines", {}),
                "updated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }

    def _python_exe(self) -> str:
        venv_py = self.root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        return str(venv_py) if venv_py.is_file() else sys.executable

    def _pump_output(self, worker: str, proc: subprocess.Popen[str], startup: threading.Event) -> None:
        buf = self._logs.setdefault(worker, deque(maxlen=250))
        if proc.stdout is None:
            return
        try:
            for line in proc.stdout:
                txt = line.rstrip("\r\n")
                if txt:
                    buf.append(txt)
                if txt == READY_PREFIX + worker:
                    startup.set()
        except Exception:
            pass
        finally:
            rc = proc.wait()
            startup.set()
            with self._lock:
                if self._procs.get(worker) is proc:
                    self._meta[worker]["exit_code"] = rc
                    self._meta[worker]["stopped_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")

    def status(self) -> dict[str, Any]:
        with self._lock:
            out: dict[str, Any] = {"read_only": self.read_only, "workers": {}}
            for name in ("gold_demo", "brent_demo", "btc_demo", "eth_demo", "multi_paper", "preflight"):
                proc = self._procs.get(name)
                alive = bool(proc is not None and proc.poll() is None)
                meta = dict(self._meta.get(name) or {})
                external = False
                if not alive and name in LIVE_WORKERS:
                    with contextlib.suppress(OSError):
                        external = worker_running(self.root, name)
                if external:
                    meta = {}  # Never attribute a previous child's PID/exit metadata to an external owner.
                out["workers"][name] = {
                    "running": alive or external,
                    "external": external,
                    "pid": proc.pid if alive and proc is not None else None,
                    "started_utc": meta.get("started_utc"),
                    "exit_code": None if alive else meta.get("exit_code"),
                    "cmd_label": meta.get("cmd_label", ""),
                    # "is this symbol really trading MetaTrader, or paper, or
                    # unable to start at all?" — answered by the start, not guessed
                    "dry_run": meta.get("dry_run"),
                    "symbol": meta.get("symbol"),
                    "needs": meta.get("needs") or [],
                }
            return out

    def get_logs(self, worker: str) -> list[str]:
        with self._lock:
            return list(self._logs.get(worker, deque()))

    def start_worker(self, worker: str, cmd: list[str], *, cmd_label: str,
                     extra: dict[str, Any] | None = None) -> dict[str, Any]:
        if self.read_only:
            return {"ok": False, "error": "Studio is in read-only mode"}
        with self._lock:
            existing = self._procs.get(worker)
            if existing is not None and existing.poll() is None:
                return {"ok": False, "error": f"{worker} is already running (pid {existing.pid})"}
            if worker in LIVE_WORKERS:
                try:
                    if worker_running(self.root, worker):
                        # An engine started by a Studio from before the last
                        # update still owns the lock for a few seconds while it
                        # finishes the tick it is on. Say that, with the run id,
                        # so the answer is not a dead end (2026-12-11).
                        return {"ok": False, "worker": worker,
                                "error": f"{worker} is running outside this Studio",
                                "holder": worker_session(self.root, worker),
                                "retryable": True,
                                "hint": ("an engine from an earlier session still "
                                         "holds this symbol; start it again in a "
                                         "few seconds — no position is touched")}
                except OSError as exc:
                    return {"ok": False, "error": f"Cannot check {worker} lock: {exc}"}
            self._logs.setdefault(worker, deque(maxlen=250)).clear()
            self._logs[worker].append(f"[STUDIO] Launching: {cmd_label}")
            env = dict(os.environ)
            env["PYTHONUNBUFFERED"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"
            env["TRADE_MCP_STUDIO_STARTING"] = worker
            try:
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(self.root),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
                    bufsize=1,
                    env=env,
                )
            except OSError as exc:
                self._logs[worker].append(f"[STUDIO] Launch failed: {exc}")
                return {"ok": False, "worker": worker, "error": f"Cannot launch {worker}: {exc}"}
            self._procs[worker] = proc
            self._meta[worker] = {
                "started_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "exit_code": None,
                "cmd_label": cmd_label,
                **(extra or {}),
            }
            startup = threading.Event()
            threading.Thread(target=self._pump_output, args=(worker, proc, startup), daemon=True).start()
        if worker in LIVE_WORKERS:
            # Simultaneous starts from two Studios can both pass the advisory
            # pre-check. The *child's* atomic acquisition decides the winner.
            if not startup.wait(5.0):
                return {"ok": True, "worker": worker, "pid": proc.pid, "status": "starting"}
            if proc.poll() is not None:
                return {"ok": False, "worker": worker, "error": "Worker failed to start; see its log."}
        return {"ok": True, "worker": worker, "pid": proc.pid}

    def stop_worker(self, worker: str, *, wait: float = 5.0) -> dict[str, Any]:
        if self.read_only:
            return {"ok": False, "error": "Studio is in read-only mode"}
        with self._lock:
            proc = self._procs.get(worker)
            if proc is None or proc.poll() is not None:
                if worker in LIVE_WORKERS and worker_running(self.root, worker):
                    return {"ok": False, "error": "This worker is owned by another process; stop it there."}
                return {"ok": True, "worker": worker, "already_stopped": True}
            self._logs.setdefault(worker, deque(maxlen=250)).append(f"[STUDIO] Stopping {worker}...")
            with contextlib.suppress(Exception):
                proc.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
        # Wait briefly outside lock so SIGINT graceful shutdown flushes JSON & closes handles
        try:
            proc.wait(timeout=max(0.5, float(wait)))
        except subprocess.TimeoutExpired:
            with contextlib.suppress(Exception):
                proc.terminate()
                proc.wait(timeout=2.0)
        if proc.poll() is None:
            with contextlib.suppress(Exception):
                proc.kill()
                proc.wait(timeout=2.0)
        if proc.poll() is None:
            return {"ok": False, "error": f"{worker} has not exited"}
        return {"ok": True, "worker": worker, "stopped": True}

    def stop_all(self, timeout: float = 0.0) -> None:
        """Stop every Studio-owned worker and wait for its process to exit.

        Called from the Studio shutdown endpoint, launcher signals and atexit.
        Waiting here is important: a browser-initiated shutdown must not leave
        worker children (or the listening socket) behind after the UI is gone.

        ``timeout`` bounds the WHOLE shutdown, not each child. The engine's own
        graceful exit can take seconds per child, and a per-child wait made
        ``scripts/stop_studio.sh`` see the Studio "still running" after its 10 s
        grace and abort the update (2026-12-11). Children that are still busy
        after the budget are SIGKILLed — the engines keep their positions either
        way, and the user asked for the Studio to stop.
        """
        deadline = time.monotonic() + float(timeout) if timeout else None
        for name in list(self._procs.keys()):
            with contextlib.suppress(Exception):
                proc = self._procs.get(name)
                if proc is None or proc.poll() is not None:
                    continue
                if self.read_only:
                    proc.terminate()
                    continue
                if deadline is not None:
                    self.stop_worker(name, wait=(max(0.5, deadline - time.monotonic())
                                                 if deadline else 5.0))
                else:
                    self.stop_worker(name)
        if self.read_only:
            # read-only supervisors never launch workers, but adopt nothing and
            # still give any externally supplied process a brief chance to exit.
            for proc in list(self._procs.values()):
                with contextlib.suppress(Exception):
                    if proc.poll() is None:
                        proc.wait(timeout=2.0)

    def handle_action(self, body: dict[str, Any]) -> dict[str, Any]:
        global _RESTART_TERMINAL_LAST
        if self.read_only:
            return {"ok": False, "error": "Controls disabled in read-only preview mode."}
        action = str(body.get("action") or "").strip()
        py = self._python_exe()
        if action == "preflight":
            return self.start_worker(
                "preflight",
                [py, str(self.root / "scripts" / "daytrade_gold_demo_live.py"), "--preflight"],
                cmd_label="daytrade_gold_demo_live.py --preflight",
            )
        if action == "start_gold":
            rm = max(0.5, min(3.0, _safe_float(body.get("risk_mult"), 1.0)))
            dry_run = bool(body.get("dry_run", False))
            if str(body.get("model") or "").strip().lower().startswith("champion"):
                return self._start_champion(dry_run=dry_run)
            gm = normalize_gold_model(body.get("model"))
            cmd = [
                py,
                str(self.root / "scripts" / "daytrade_gold_demo_live.py"),
                "--risk-mult",
                f"{rm:.2g}",
                "--model",
                gm,
                "--record",
            ]
            if not dry_run:
                cmd.append("--execute-demo")
            lbl = f"Gold {'DRY-RUN' if dry_run else 'MT5 DEMO LIVE'} ({rm:.2g}x · {gm} + Record)"
            return self.start_worker("gold_demo", cmd, cmd_label=lbl)
        if action in ("open_mt5", "open_terminal"):
            res = open_mt5_if_closed()
            return {"ok": bool(res.get("ok")), **res}
        if action == "restart_mt5":
            # A running-but-disconnected terminal is the one failure the engines
            # cannot survive on their own: the EA keeps answering with the last
            # quote, so nothing errors and nothing trades. Kill by pid + reopen.
            from trade_mcp import mt5_terminal

            res = mt5_terminal.restart_terminal()
            print(f"[STUDIO] restart_mt5: {json.dumps(res, ensure_ascii=False)}",
                  flush=True)
            _RESTART_TERMINAL_LAST = dict(res)
            out = {"ok": bool(res.get("ok")), **res}
            # The browser's runControl() shows ``error`` when ok is false; without
            # it a failed restart would only say "Action blocked" and the reason
            # (no exe, wine missing, still alive) would be invisible.
            if not out["ok"]:
                start = res.get("start") if isinstance(res.get("start"), dict) else {}
                out["error"] = (res.get("reason") or start.get("reason") or
                                "the terminal did not come back — see the Studio log")
            else:
                out["status"] = (f"ترمینال دوباره باز شد: {len(res.get('killed') or [])} "
                                 f"پروسه بسته شد")
            return out
        if action == "restart_engine":
            worker = str(body.get("worker") or "").strip()
            known = {e["worker"] for e in self._CHAMPION_ENGINES} | {"gold_demo"}
            if worker not in known:
                return {"ok": False, "error": f"unknown worker: {worker or '(empty)'}"}
            # An engine restart is also the moment to bring a closed terminal
            # back: without it the new process would only wait for an EA that
            # nobody is going to start (2026-12-11).
            terminal = open_mt5_if_closed()
            # A stop never closes a position: the engine exits, SL/TP stay on
            # the broker, and the start below adopts it again.
            stop = self.stop_worker(worker, wait=6.0)
            # Exactly what the stop did, so the toast is never a bare "failed":
            # "stopped", "was not running", or a real reason.
            stop_label = ("stopped" if stop.get("stopped")
                          else "was not running" if stop.get("already_stopped")
                          else "stop failed")
            if not stop.get("ok"):
                return {**stop, "worker": worker, "terminal": terminal,
                        "stop": stop_label,
                        "error": (f"{worker} could not be stopped: "
                                  f"{stop.get('error') or 'unknown reason'}"),
                        "hint": ("the old process still owns this engine; let it "
                                 "finish the tick it is on and press restart "
                                 "again — no position was closed")}
            dry = bool(body.get("dry_run", False))
            if worker in {e["worker"] for e in self._CHAMPION_ENGINES}:
                # `only` restarts just this worker; the other three stay as they are
                res = self._start_champion(dry_run=dry, only=[worker])
                # The per-worker truth: ``start`` is a summary about gold.
                start = dict((res.get("workers") or {}).get(worker) or res)
                if not start.get("ok"):
                    start.setdefault("error", res.get("error"))
                    start.setdefault("needs", res.get("needs") or [])
                else:
                    start["ok"] = True
            else:
                start = self.start_worker(
                    worker,
                    [self._python_exe(),
                     str(self.root / "scripts" / "daytrade_gold_demo_live.py")],
                    cmd_label="gold demo",
                )
            start = {**start, "worker": worker, "terminal": terminal,
                     "stop": stop_label}
            start["status"] = start.get("status") or ("starting" if start.get("ok") else "failed")
            if not start.get("ok"):
                start["error"] = (start.get("error")
                                  or "the worker did not start — see its log")
            if terminal.get("started"):
                start["note"] = "MetaTrader was closed and is opening now"
            return start
        if action == "stop_gold":
            r_gold = self.stop_worker("gold_demo")
            results = {"gold_demo": r_gold}
            for eng in self._CHAMPION_ENGINES:
                if eng["worker"] != "gold_demo":
                    results[eng["worker"]] = self.stop_worker(eng["worker"])
            return {"ok": all(r.get("ok") for r in results.values()), **results}
        if action == "start_multi":
            preset = str(body.get("preset") or "all").strip()
            if preset not in ("proven", "top4", "all"):
                preset = "all"
            wm = normalize_wave_model(body.get("model"))
            cmd = [
                py,
                str(self.root / "scripts" / "daytrade_multi_symbol_live.py"),
                "--preset",
                preset,
                "--model",
                wm,
                "--record",
            ]
            return self.start_worker(
                "multi_paper",
                cmd,
                cmd_label=f"Multi-Symbol Paper (--preset {preset} --model {wm} + Record)",
            )
        if action == "stop_multi":
            return self.stop_worker("multi_paper")
        if action == "close_gold":
            return close_gold_demo_positions(self.root, expected_tickets=body.get("tickets"))
        if action == "close_paper":
            return close_paper_position(self.root, body)
        return {"ok": False, "error": f"Unknown action: {action}"}

    # Champion live engines: Gold + Brent, mothers + ten sequential
    # children + bad-hour removal; the 3-loss chain is disabled for now
    # (--no-chain), per the 2026 Alpari audit choice (bad-hour only was
    # the strongest row for both symbols).
    _CHAMPION_ENGINES = CHAMPION_ENGINE_SPECS

    def _start_champion(self, *, dry_run: bool,
                        only: list[str] | None = None) -> dict[str, Any]:
        """Champion algorithm on Gold + Brent: baseline mothers + ten
        sequential children + bad-hour removal (chain disabled),
        executed live on the demo account by the standalone champion
        trader, one worker per symbol."""
        py = self._python_exe()
        trader = (self.root / "champions-offline" / "scripts"
                  / "champions_live_trader.py")
        if not trader.exists():
            return {"ok": False, "error": f"champion trader not found: {trader}"}
        fd = os.environ.get("TRADE_MCP_FILES_DIR", "").strip()
        if not fd:
            try:
                from trade_mcp.bridge.file import discover_files_dirs

                found = discover_files_dirs()
                fd = str(found[0]) if found else ""
            except Exception:
                fd = ""
        if not fd:
            return {"ok": False,
                    "error": "TRADE_MCP_FILES_DIR is not set and no MT5 "
                             "MQL5/Files directory was discovered"}
        results: dict[str, Any] = {}
        for eng in self._CHAMPION_ENGINES:
            if only is not None and eng["worker"] not in only:
                continue
            sym = eng["symbol"]
            cmd = [py, str(trader), "--files-dir", fd,
                   "--symbol", sym,
                   "--magic-mother", str(eng["magic_mother"]),
                   "--magic-child", str(eng["magic_child"]),
                   "--no-chain",
                   # hold the Studio's live-worker lock: start_worker() waits for
                   # the READY line, so a slow layout/warm-up is not "failed".
                   "--worker-name", eng["worker"],
                   "--state-dir", str(self.root / "champions-offline"
                                      / eng["state_subdir"])]
            # Without a CSV the engine can only ever start if a layout file
            # already exists; it cannot learn one. Say that here, in the start
            # result, instead of letting the worker die with a sentence nobody
            # reads (2026-12-11: three symbols had no CSV).
            csvs = (sorted(Path(fd).glob(f"{sym}_m1_*.csv"))
                    + sorted(Path(fd).glob(f"{sym}_M1*.csv")))
            layout_file = (self.root / "champions-offline"
                           / eng["state_subdir"] / "layout.json")
            needs = []
            if not csvs and not layout_file.exists():
                needs.append(f"no {sym}_m1_*.csv export and no layout.json: "
                             f"run ExportSymbolsM1 in MT5 for {sym} "
                             f"(InpSymbols={sym}, InpFrom=2024.01.01 00:00, "
                             f"InpTo=0, InpServerOffsetHours=2) — without it this "
                             f"engine cannot trade anything")
            if csvs:
                newest = max(csvs, key=lambda p: p.stat().st_mtime)
                cmd += ["--history-csv", str(newest)]
            if dry_run:
                cmd.append("--dry-run")
            lbl = (f"{eng['label']} CHAMPION baseline+10children "
                   f"({'DRY-RUN' if dry_run else 'MT5 DEMO LIVE'})")
            res = self.start_worker(eng["worker"], cmd, cmd_label=lbl,
                                    extra={"dry_run": bool(dry_run),
                                           "symbol": sym, "needs": needs})
            if not res.get("ok") and "already running" in str(res.get("error") or ""):
                res = {"ok": True, "worker": eng["worker"],
                       "status": "already running"}
            if needs:
                res = {**res, "ok": False, "dry_run": bool(dry_run),
                       "needs": needs, "symbol": sym}
                print(f"[STUDIO][champion] {eng['worker']}: {needs[0]}", flush=True)
            else:
                res = {**res, "dry_run": bool(dry_run), "symbol": sym}
            results[eng["worker"]] = res
        gold = results.get("gold_demo") or {}
        # ``only=[worker]`` means only that one engine was started: the answer
        # must be about THAT engine, not about gold. Returning gold's verdict
        # made restarting Bitcoin report gold's result — and when gold was not
        # in the request, a pointless ``ok: false`` (2026-12-11).
        head = (results.get(only[0]) if only else gold) or gold
        return {"ok": bool(head.get("ok")),
                "worker": (only[0] if only else "gold_demo"),
                "pid": head.get("pid"),
                "error": head.get("error"),
                "needs": head.get("needs") or [],
                "workers": results}

def open_mt5_if_closed(ea: dict[str, Any] | None = None) -> dict[str, Any]:
    """Open MetaTrader when the EA is gone; return the sentence to show.

    The EA only answers while the terminal is open, so a dead heartbeat almost
    always means "MT5 is closed". Bringing it back is the app's job — the engines
    then reconnect on their own (2026-12-11: MT5 was closed and the Studio just
    said 'EA down' forever). Only a *closed* terminal is opened: with MT5 running
    and the EA silent, the problem is the EA, not the terminal.
    """
    state = (ea or {}).get("terminal")
    if isinstance(state, dict) and state:
        return state                      # already decided by this page's probe
    try:
        from trade_mcp import broker_clock as bc

        return bc.ensure_terminal_if_closed() or {
            "ok": True, "started": False, "already_running": True,
            "reason": "MetaTrader is running — if the EA is silent, put "
                      "TradeMCPFile on a chart and switch Algo Trading on"}
    except Exception as exc:                              # noqa: BLE001
        return {"ok": False, "started": False,
                "reason": f"could not check MetaTrader: {exc}"}


def _champion_ea_status() -> dict[str, Any]:
    """EA file-bridge status for the champion autostart wait loop."""
    fd = (os.environ.get("TRADE_MCP_FILES_DIR")
          or os.environ.get("FILES_DIR") or "").strip()
    if not fd:
        try:
            from trade_mcp.bridge.file import discover_files_dirs

            found = discover_files_dirs()
            fd = str(found[0]) if found else ""
        except Exception:
            fd = ""
    if not fd:
        return {}
    try:
        from trade_mcp.bridge.file import FileBridge

        return FileBridge(fd).status() or {}
    except Exception:
        return {}


# The champion's four symbols: baseline mothers + ten sequential children +
# bad-hour removal (the 3-loss chain is off, --no-chain). One source of truth —
# the Studio class attribute and champion_params() both read it.
def _read_text_lines(path: Path, *, tail_bytes: int = 262144) -> list[str]:
    """Last ``tail_bytes`` of a text file as lines ("" when unreadable)."""
    try:
        with path.open("rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - tail_bytes))
            raw = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    return [ln for ln in raw.splitlines() if ln.strip()]


def _read_json_file(path: Path) -> dict[str, Any]:
    try:
        with path.open(encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def champion_params(root: Path) -> dict[str, Any]:
    """The champion's own parameters, read from what the engines wrote.

    The Studio header said "Model: V5 + M5 Pullback Pro (Default · Best)" while
    the engines running were the CHAMPION (baseline mothers + 10 sequential
    children) — two different strategies. This returns the real numbers:
    ``layout.json`` (candles, bad buckets, capital, build time) and the engine's
    own ``trader.log`` (symbol, spec, live/dry_run). Nothing is invented.
    """
    base = root / "champions-offline"
    rows: list[dict[str, Any]] = []
    for spec in CHAMPION_ENGINE_SPECS:
        symbol = spec["symbol"]
        worker = spec["worker"]
        dirname = spec["state_subdir"]
        state_dir = base / dirname
        layout = _read_json_file(state_dir / "layout.json")
        state = _read_json_file(state_dir / "state.json")
        lines = _log_day_lines(_read_text_lines(state_dir / "trader.log"))
        live_line = next((ln for ln in reversed(lines) if "LIVE on " in ln), "")
        spec_line = next((ln for ln in reversed(lines) if ln.split("] ", 1)[-1].startswith("symbol ")), "")
        m = re.search(r"dry_run=(\w+)", live_line)
        dry_run = (m.group(1) == "True") if m else None
        m = re.search(r"poll=([\d.]+)s", live_line)
        poll = float(m.group(1)) if m else None
        rows.append({
            "worker": worker,
            "symbol": symbol,
            "label": spec["label"],
            "magic_mother": spec["magic_mother"],
            "magic_child": spec["magic_child"],
            "state_dir": dirname,
            "model": CHAMPION_MODEL_LABEL,
            "live": (live_line.split("] ", 1)[-1] if live_line else None),
            "dry_run": dry_run,
            "poll": poll,
            "log_found": bool(lines),
            "log_updated_utc": (lines[-1][:20].lstrip("[") if lines else None),
            "layout": {
                "candles": layout.get("candles") or {},
                "bad_buckets": layout.get("bad_buckets") or {},
                "engine_capital_usd": layout.get("engine_capital_usd"),
                "built_utc": layout.get("built_utc"),
                "clock_fix": layout.get("clock_fix"),
                "exists": bool(layout),
            },
            "stats": (state.get("stats") or {}) if state else {},
            "state_updated": state.get("updated") if state else None,
            "spec_line": (spec_line.split("] ", 1)[-1] if spec_line else None),
            # The engine's own live view: the last tick it received (and how long
            # ago), the EA's terminal_connected flag, and the m5/h1 decision that
            # the last closed bar produced. Without these the Studio can only say
            # "0 trades" and the operator cannot tell a quiet market from a dead
            # feed (2026-12-15: the tick was 2h22m old and nothing said so).
            "feed": (state.get("feed") or {}) if state else {},
            "engine_snapshot": (state.get("engine_snapshot") or {}) if state else {},
        })
    return {
        "ok": True,
        "model": CHAMPION_MODEL_LABEL,
        "symbols": list(CHAMPION_SYMBOLS),
        "magic_labels": CHAMPION_MAGIC_LABELS,
        "engines": rows,
        "note": ("پارامترها از layout.json و trader.log خود موتورها خوانده می‌شوند؛ "
                 "هیچ عددی دستی نوشته نشده است."),
    }


def _champion_feed_summary(root: Path) -> dict[str, Any]:
    """Per-symbol market-data state, read from the engines' own ``state.json``.

    A quiet engine and a dead feed look identical on the P/L line. This is the
    one place that separates them: the last tick the engine received and how old
    it is, the EA's ``terminal_connected`` flag, and the engine's own reason for
    the last closed bar (the m5/h1 status it already computes). Nothing here is
    invented — every value is read from a file the engine wrote.
    """
    now = time.time()
    rows: list[dict[str, Any]] = []
    try:
        params = champion_params(root)
    except Exception:                                        # noqa: BLE001
        params = {"engines": []}
    for eng in params.get("engines") or []:
        fd = eng.get("feed") or {}
        snap = eng.get("engine_snapshot") or {}
        updated = _parse_iso_ts(fd.get("updated"))
        age = round(now - float(updated), 1) if updated else None
        frozen = _safe_float(fd.get("frozen_seconds"), 0.0)
        conn = fd.get("terminal_connected")
        m5 = snap.get("m5") or {}
        h1 = snap.get("h1") or {}
        rows.append({
            "symbol": eng.get("symbol"),
            "worker": eng.get("worker"),
            "last_tick_utc": fd.get("last_tick_utc"),
            "feed_age_seconds": age,
            "frozen_seconds": frozen,
            "terminal_connected": conn,
            "ea_login": fd.get("ea_login"),
            "m5_status": m5.get("status"),
            "m5_bar_utc": m5.get("bar_utc"),
            "m5_atr": m5.get("atr_m5"),
            "h1_status": h1.get("status"),
            "h1_bar_utc": h1.get("bar_utc"),
            "h1_atr": h1.get("atr_h1"),
        })
    # "Dead" means the engine cannot make a new bar, so it cannot trade. The
    # EA's ``terminal_connected`` flag alone is not that: on 2026-12-17 it read
    # False for hours while the engines kept writing fresh state and the M5
    # candle advanced, so it painted all four symbols as a dead feed and told
    # the user nothing was trading. A frozen feed / stale state / no login is
    # the real condition; the flag stays visible on the row for diagnosis.
    dead = [r for r in rows if str(r["ea_login"]) == "0"
            or (r["frozen_seconds"] or 0.0) >= 90.0
            or (r["feed_age_seconds"] is not None and r["feed_age_seconds"] > 120.0)]
    return {"ok": True, "now_ts": now, "rows": rows,
            "last_restart": _RESTART_TERMINAL_LAST,
            "dead_symbols": [str(r["symbol"]) for r in dead],
            "note": ("آخرین تیک و آخرین تصمیم موتورها از state.json خودشان خوانده می‌شود؛ "
                     "خوراک جمع‌شده یعنی موتور نمی‌تواند کندل تازه بسازد و معامله‌ای نمی‌زند.")}


_CHAMPION_OPEN_CACHE: dict[str, Any] = {"key": "", "ts": 0.0, "rows": []}


def champion_open_positions(root: Path, *, max_age: float = 20.0) -> list[dict[str, Any]]:
    """Champion positions that are STILL OPEN, asked from the broker (cached).

    The "معاملات باز" panel used to read only the engines' own reports, so it
    said "no confirmed open trade" while BTC 414621883 was open for 20 h. The
    broker is the authority; the answer is cached so a 5 s poll cannot hammer
    the EA.
    """
    from trade_mcp import broker_clock as bc
    from trade_mcp import shadow_audit as sa

    try:
        files_dir = bc.resolve_files_dir(root) or ""
    except Exception:                                            # noqa: BLE001
        files_dir = ""
    key = f"{root}|{files_dir}"
    now = time.time()
    if key == _CHAMPION_OPEN_CACHE["key"] and now - _CHAMPION_OPEN_CACHE["ts"] <= max_age:
        return list(_CHAMPION_OPEN_CACHE["rows"])
    rows: list[dict[str, Any]] = []
    if files_dir:
        try:
            offset, _src = bc.read_server_offset(files_dir)
            data = sa._open_positions(files_dir, offset)
            rows = [r for r in (data.get("rows") or []) if r.get("champion")]
        except Exception:                                        # noqa: BLE001
            rows = []
    _CHAMPION_OPEN_CACHE.update(key=key, ts=now, rows=rows)
    return list(rows)


def champion_board_rows(root: Path, supervisor: Any = None) -> dict[str, dict[str, Any]]:
    """Per champion symbol: engine state + broker-confirmed positions.

    The board used to describe the four champion symbols with the V5 paper
    world: XAU read the (stopped) gold-demo worker and said "موتور خاموش است"
    while the champion XAU engine was running, and BRN/BTC/ETH read a paper
    snapshot. The champion engines are the ones actually trading the demo
    account, so their row must come from ``layout.json``/``trader.log`` (via
    champion_params), the broker's open positions (champion_open_positions)
    and the broker's closed deals (champion_closed_deals) — the engine's own
    ``MOTHER CLOSED`` line carries only the mother's net, so it is the fallback,
    not the source of truth.
    """
    from trade_mcp import champion_ledger as cl

    params = champion_params(root)
    opens = champion_open_positions(root)
    workers: dict[str, Any] = {}
    if supervisor is not None:
        try:
            workers = (supervisor.status() or {}).get("workers") or {}
        except Exception:                                        # noqa: BLE001
            workers = {}
    closed: dict[str, list[dict[str, Any]]] = {}
    try:
        for ev in cl.read_log_events(root):
            if ev.get("kind") != "mother_open" or ev.get("net_usd") is None:
                continue
            if str(ev.get("status") or "").startswith("باز"):
                continue
            closed.setdefault(str(ev.get("symbol")), []).append(ev)
    except Exception:                                            # noqa: BLE001
        closed = {}
    # Closed P/L and the trade count come from the broker when it answers: the
    # engine log's ``MOTHER CLOSED`` carries only the mother's net, so a board
    # fed on the log alone understates the account (2026-12-17: ETH -23.22
    # instead of the broker's -131.78 for the mother and its two children).
    closed_pnl_mt5: dict[str, float] = {}
    closed_pos_mt5: dict[str, set] = {}
    try:
        from trade_mcp import broker_clock as bc

        files_dir = bc.resolve_files_dir(root) or ""
    except Exception:                                            # noqa: BLE001
        files_dir = ""
    if files_dir:
        try:
            deals = cl.champion_closed_deals(root, files_dir).get("deals") or []
        except Exception as _exc:                                # noqa: BLE001
            print(f"[STUDIO] champion_closed_deals failed: "
                  f"{type(_exc).__name__}: {_exc}", flush=True)
            deals = []
        for d in deals:
            if d.get("entry") != "out":
                continue
            sym_d = str(d.get("symbol") or "")
            if not sym_d:
                continue
            closed_pnl_mt5[sym_d] = round(closed_pnl_mt5.get(sym_d, 0.0)
                                          + float(d.get("net_usd") or 0.0), 2)
            closed_pos_mt5.setdefault(sym_d, set()).add(str(d.get("position_id") or ""))
    out: dict[str, dict[str, Any]] = {}
    for eng in params["engines"]:
        sym = str(eng["symbol"])
        w = workers.get(str(eng["worker"])) or {}
        running = bool(w.get("running"))
        sym_opens = [p for p in opens if p.get("symbol") == sym]
        trs = closed.get(sym, [])
        log_closed_pnl = round(sum(float(t.get("net_usd") or 0.0) for t in trs), 2)
        if sym in closed_pos_mt5:
            closed_pnl = closed_pnl_mt5.get(sym, 0.0)
            trades = len(closed_pos_mt5[sym])
            closed_source = "mt5"
        else:
            closed_pnl = log_closed_pnl
            trades = len(trs)
            closed_source = "engine_log"
        open_pnl = round(sum(_safe_float(p.get("profit")) for p in sym_opens), 2)
        stats = eng.get("stats") or {}
        if sym_opens:
            status = "IN_TRADE"
        elif running:
            status = "SCANNING"
        elif eng.get("log_found"):
            status = "STOPPED"
        else:
            status = "NOT_MONITORED"
        out[sym] = {
            "symbol": sym,
            "worker": eng["worker"],
            "label": eng["label"],
            "running": running,
            "dry_run": eng.get("dry_run"),
            "poll": eng.get("poll"),
            "log_found": eng.get("log_found"),
            "log_updated_utc": eng.get("log_updated_utc"),
            "live": eng.get("live"),
            "open_count": len(sym_opens),
            "open_pnl_usd": open_pnl,
            "trades": trades,
            "closed_pnl_usd": closed_pnl,
            "closed_pnl_source": closed_source,
            "pnl_usd": round(closed_pnl + open_pnl, 2),
            "mode": (("DRY RUN" if eng.get("dry_run") else "LIVE") if running else "STOPPED"),
            "role": "DEMO",
            "radar": {"status": status, "pct_to_trigger": 0},
            "entry_state": {
                "status": status,
                "engine_detail": eng.get("live"),
                "ticks_processed": stats.get("mothers_opened"),
                "ticks_recorded": stats.get("mothers_closed"),
                # the text report reads these keys for every board row
                "seeded_m1_bars": stats.get("seeded_m1_bars"),
                "updated_utc": eng.get("state_updated"),
                "last_quote_received_ts": None,
            },
        }
    return out


_RESTART_TERMINAL_AT: float = float("-inf")
_RESTART_TERMINAL_LAST: dict[str, Any] | None = None
RESTART_TERMINAL_COOLDOWN = 300.0
# A restart only helps if the feed comes back afterwards, and the terminal needs
# time to boot, log in and re-attach the EA. So after a restart the next check
# is held off for a grace period, and if the feed is *still* frozen when it
# ends the attempt is counted and the wait grows. The cooldown alone was not
# enough: on 2026-12-22 the Studio restarted the terminal every 5 minutes, 40
# times, and each cycle killed the terminal the previous cycle had just started
# (started pid 157241 -> killed 157243 -> started 158833 -> ...), so the broker
# link never came back. Proof of a fresh tick, then a backoff, then a stop.
RESTART_FEED_GRACE = 240.0
RESTART_MAX_ATTEMPTS = 3
_RESTART_FEED_DEADLINE: float | None = None
_RESTART_ATTEMPTS = 0
_RESTART_COOLDOWN = RESTART_TERMINAL_COOLDOWN


def _market_likely_open(now: datetime | None = None) -> bool:
    """A frozen feed on a weekend/rollover is the market closed, not a dead link.

    Without this the auto-restart would kill the terminal once per cooldown for
    the whole weekend: the feed always freezes when there is no market, and a
    restart cannot invent quotes. Weekday/hour only — MT5 stays the authority.
    """
    now = now or datetime.now(timezone.utc)
    weekday, hour = now.weekday(), now.hour
    if weekday == 5:                       # Saturday
        return False
    if weekday == 6 and hour < 22:         # Sunday before the 22:00 UTC open
        return False
    if weekday == 4 and hour >= 21:        # Friday after the 21:00 UTC close
        return False
    if hour == 21:                         # daily rollover break
        return False
    return True


def _champion_feed_frozen(root: Path) -> bool:
    """Is a *live* engine's market-data feed frozen? (the restart trigger)"""
    for spec in CHAMPION_ENGINE_SPECS:
        try:
            st = _read_json_file(root / "champions-offline" / spec["state_subdir"] / "state.json")
        except Exception:                                    # noqa: BLE001
            st = {}
        feed = st.get("feed") or {}
        if _safe_float(feed.get("frozen_seconds"), 0.0) < 120.0:
            continue
        # A stale state.json is a dead engine, not a dead feed: restarting the
        # terminal cannot revive a trader that is not running, and doing it
        # every cooldown would kill a terminal somebody deliberately stopped.
        updated = _parse_iso_ts(feed.get("updated"))
        if updated is not None and time.time() - updated > 300.0:
            continue
        return True
    return False


def _maybe_restart_terminal(root: Path, *, now: datetime | None = None) -> dict[str, Any] | None:
    """Restart the terminal when the engines' market-data feed is frozen.

    The frozen feed is the ground truth, so it is the trigger. The EA's
    ``terminal_connected`` flag is NOT required: on 2026-12-16/17 the terminal
    reported "connected" (or the flag was unreadable) from 21:54Z to 01:30Z
    while no quote arrived for 4.5 h, so the old ``flag False AND frozen``
    gate never fired and the app sat blind while the broker stopped out three
    ETH positions. A quiet market is still not a reason to kill the terminal
    (``frozen_seconds`` stays 0), and a weekend/rollover freeze is skipped.

    The restart is the easy half; the hard half is not restarting forever. A
    restart is followed by a grace period in which the feed must come back on
    its own. If it does, the streak is forgotten. If it does not, the attempt
    is counted, the next wait doubles, and after ``RESTART_MAX_ATTEMPTS`` the
    Studio stops and says the terminal opens but the broker link stays down —
    a loop that kills a freshly started terminal every few minutes is worse
    than no restart at all (2026-12-22: 40 kills, feed never returned).
    """
    global _RESTART_TERMINAL_AT, _RESTART_TERMINAL_LAST, _RESTART_FEED_DEADLINE
    global _RESTART_ATTEMPTS, _RESTART_COOLDOWN
    now_m = time.monotonic()
    if now_m - _RESTART_TERMINAL_AT < _RESTART_COOLDOWN:
        return None
    if not _champion_feed_frozen(root):
        if _RESTART_ATTEMPTS:
            print(f"[STUDIO] feed is fresh again after {_RESTART_ATTEMPTS} "
                  f"terminal restart(s) — restart streak cleared", flush=True)
        _RESTART_ATTEMPTS = 0
        _RESTART_FEED_DEADLINE = None
        _RESTART_COOLDOWN = RESTART_TERMINAL_COOLDOWN
        return None
    if not _market_likely_open(now):
        return None
    if _RESTART_FEED_DEADLINE is not None:
        if now_m < _RESTART_FEED_DEADLINE:
            return None          # the last restart is still being given its chance
        _RESTART_FEED_DEADLINE = None
        if _RESTART_ATTEMPTS >= RESTART_MAX_ATTEMPTS:
            _RESTART_TERMINAL_AT = now_m
            _RESTART_COOLDOWN = 3600.0
            res = {"ok": False, "gave_up": True, "attempts": _RESTART_ATTEMPTS,
                   "reason": (f"{_RESTART_ATTEMPTS} terminal restarts did not bring "
                              f"the feed back — the terminal opens but the broker "
                              f"link stays down. Check MT5 by hand (login, server, "
                              f"internet); automatic restarts are paused for an hour.")}
            print(f"[STUDIO] auto restart_mt5 GAVE UP: "
                  f"{json.dumps(res, ensure_ascii=False)}", flush=True)
            _RESTART_TERMINAL_LAST = dict(res)
            return dict(res)
        print(f"[STUDIO] feed still frozen {_RESTART_ATTEMPTS} restart(s) later "
              f"-> restarting again", flush=True)
    _RESTART_ATTEMPTS += 1
    _RESTART_TERMINAL_AT = now_m
    _RESTART_FEED_DEADLINE = now_m + RESTART_FEED_GRACE
    _RESTART_COOLDOWN = RESTART_TERMINAL_COOLDOWN * (2 ** _RESTART_ATTEMPTS)
    try:
        from trade_mcp import mt5_terminal

        res = mt5_terminal.restart_terminal()
    except Exception as exc:                                 # noqa: BLE001
        res = {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}
    res = dict(res)
    res["attempt"] = _RESTART_ATTEMPTS
    res["feed_must_recover_within_s"] = RESTART_FEED_GRACE
    print(f"[STUDIO] auto restart_mt5 (terminal disconnected + feed frozen): "
          f"{json.dumps(res, ensure_ascii=False)}", flush=True)
    _RESTART_TERMINAL_LAST = dict(res)
    return dict(res)


def champion_broker_clock(root: Path) -> dict[str, Any]:
    """EA state + broker-server clock for the Studio header and ledger.

    The three clocks (UTC log, Tehran display, broker server on deals) are
    the thing that looked "wrong" on 2026-12-11; this endpoint is the single
    place that measures the third one instead of assuming it.
    """
    from trade_mcp import broker_clock as bc

    files_dir = bc.resolve_files_dir(root)
    ea = bc.probe_ea_cached(files_dir) if files_dir else {}
    if not ea:
        # Nothing to probe (no Files dir): still answer the question the user
        # actually asked — is the terminal open, and can we open it?
        ea = {"ea_connected": False,
              "reason": "no MT5 MQL5/Files directory found (set TRADE_MCP_FILES_DIR)"}
        opened = bc.ensure_terminal_if_closed()
        if opened is not None:
            ea["terminal"] = opened
    elif not ea.get("ea_connected"):
        # A Files dir exists but the EA is silent: until 2026-12-12 this branch
        # returned "EA down" and never asked whether the *terminal* was closed,
        # so a closed MT5 was reported forever and nothing reopened it. The two
        # facts are different: terminal gone -> open it (that is this app's
        # job); terminal running + EA silent -> the EA is not on a chart, and
        # starting a second terminal would not help (ensure_terminal_if_closed
        # already makes that distinction and has the 60 s cooldown).
        opened = bc.ensure_terminal_if_closed()
        if opened is not None:
            ea["terminal"] = opened
    else:
        # The EA answers, so the terminal is up — but it can still be disconnected
        # from the broker, which freezes every engine with no error at all (the
        # EA keeps returning the last quote). The frozen feed is the ground
        # truth, so the EA's own ``terminal_connected`` flag is not required: on
        # 2026-12-16/17 it read True (or was unreadable) for 4.5 h while no quote
        # arrived, so the old ``flag False AND frozen`` gate never fired.
        restarted = _maybe_restart_terminal(root)
        if restarted is not None:
            ea["terminal_restart"] = restarted
    now = time.time()
    row = bc.time_row(now, server_offset=ea.get("server_offset_seconds"))
    return {
        "ok": True,
        "files_dir": files_dir,
        "ea": ea,
        "clock_source": (ea or {}).get("server_offset_source") or "",
        "ea_gmt_hint": (ea or {}).get("server_offset_ea_hint"),
        "host_clock_matches_ea": (ea or {}).get("host_clock_matches_ea"),
        "now": row,
        "note": "utc = log clock, tehran = UTC+3:30, srv = broker server clock (measured)",
    }


def _log_day_lines(lines: list[str], day: str | None = None) -> list[str]:
    """Keep only the lines of the current run (or of ``day``).

    ``trader.log`` used to be appended forever: a file from 2026-12-09 still
    showed the 2026-12-10 outage, so the Studio looked permanently broken. The
    viewer now starts at the last ``===== new process`` marker (written on each
    engine start) and otherwise filters by the UTC date in the line stamp.
    """
    if not lines:
        return []
    marker = "===== new process"
    for i in range(len(lines) - 1, -1, -1):
        if marker in lines[i][:80]:
            return lines[i:]
    want = day or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    kept = [ln for ln in lines if ln.startswith(f"[{want}")]
    # No marker (engine older than this build) and nothing from today: show a
    # short tail but the caller must say it is from an earlier run, never let
    # yesterday's outage look like today's.
    return kept or lines[-20:]


def _archived_runs(path: Path) -> list[str]:
    try:
        return sorted((p.name for p in path.parent.glob(f"{path.stem}-*.log")), reverse=True)[:10]
    except OSError:
        return []


def champion_engine_log(root: Path, worker: str, *, limit: int = 400,
                        supervisor: Any = None, scope: str = "today",
                        all_days: bool = False) -> dict[str, Any]:
    """Tail of one champion engine's ``trader.log`` (Studio- or boot-started).

    ``scope``: ``today`` (default) = the current run only, ``all`` = the whole
    file on disk. Yesterday's lines are still on disk (and in the rotated
    ``trader-<stamp>.log`` files) — they are just not mixed into today's view.
    """
    from trade_mcp import broker_clock as bc
    from trade_mcp import champion_ledger as cl

    info = CHAMPION_ENGINE_LOGS.get(worker)
    if info is None:
        return {"ok": False, "error": f"unknown champion worker: {worker}", "lines": []}
    symbol, subdir = info
    path = Path(root) / "champions-offline" / subdir / "trader.log"
    raw_lines: list[str] = []
    if path.is_file():
        try:
            with path.open("rb") as fh:
                fh.seek(0, 2)
                size = fh.tell()
                fh.seek(max(0, size - 2048 * 1024))
                raw = fh.read().decode("utf-8", errors="replace")
            raw_lines = [ln for ln in raw.splitlines() if ln.strip()]
        except OSError as exc:
            return {"ok": False, "error": str(exc), "worker": worker, "symbol": symbol, "lines": []}
    if all_days or scope == "all":
        scoped, only_older = raw_lines, False
    else:
        scoped = _log_day_lines(raw_lines)
        only_older = bool(scoped) and not any(
            ln.startswith(f"[{datetime.now(timezone.utc):%Y-%m-%d}") for ln in scoped)
    lines = scoped[-max(1, int(limit)):]
    prog = supervisor.get_logs(worker) if supervisor is not None else []
    if not lines and prog:
        lines = list(prog)
    files_dir = bc.resolve_files_dir(Path(root))
    ea = bc.probe_ea_cached(files_dir) if files_dir else {}
    events = cl.parse_log_lines(lines, symbol) if lines else []
    events = cl.collapse_loop_errors(events)
    # Fill srv_offset/srv_label even when the EA cannot be probed right now.
    cl._apply_server_clock(events, (ea or {}).get("server_offset_seconds"))
    stamp = None
    if path.is_file():
        try:
            stamp = path.stat().st_mtime
        except OSError:
            stamp = None
    # "Is this process older than the code?" — the engine prints its own
    # checkout stamp on startup, so a stale process is visible, not guessable.
    running_code = None
    for ln in reversed(scoped):
        if "new process pid=" in ln:
            running_code = ln.split("code=", 1)[-1].split(" (", 1)[0].strip()
            break
    repo_code = None
    try:
        import subprocess
        repo_code = subprocess.run(
            ["git", "-C", str(root), "log", "-1", "--format=%h %ad", "--date=short"],
            capture_output=True, text=True, timeout=3.0).stdout.strip() or None
    except Exception:  # noqa: BLE001 - a missing git must not break the Studio
        repo_code = None
    return {
        "ok": True,
        "worker": worker,
        "symbol": symbol,
        "path": str(path),
        "exists": path.is_file(),
        "mtime": stamp,
        "age_seconds": round(max(0.0, time.time() - stamp), 1) if stamp else None,
        "scope": "all" if (all_days or scope == "all") else "today",
        "file_lines": len(raw_lines),
        "today_lines": len(scoped),
        "older_lines_hidden": max(0, len(raw_lines) - len(scoped)),
        "only_older": only_older,
        "archived_runs": _archived_runs(path),
        "code_running": running_code,
        "code_on_disk": repo_code,
        "code_stale": bool(running_code and repo_code and running_code.split()[0] != repo_code.split()[0]),
        "lines": lines,
        # Copy/read view: identical text minus the bridge-timeout flood, one
        # NOTE line per outage window (the file on disk is never touched).
        "without_loop_errors": cl.condense_loop_errors(lines) if lines else [],
        "events": events,
        "day": (events[-1].get("day") if events else None),
        "loop_error_windows": sum(1 for e in events if e["kind"] == "loop_error"),
        "ea": {"connected": bool(ea.get("ea_connected")),
               "server_offset_label": ea.get("server_offset_label") or "UTC?",
               "reason": ea.get("reason") or ""},
    }


AUTOSTART_SETTLE_SECONDS = 45.0


def _explain_start(supervisor: "ProcessSupervisor", worker: str, res: dict[str, Any]) -> str:
    """Human reason why a worker did not come up (never an empty "failed")."""
    if res.get("error"):
        return str(res["error"])
    meta = (supervisor._meta.get(worker) or {})  # noqa: SLF001 - same object
    tail = list(supervisor.get_logs(worker))[-6:]
    interesting = [ln for ln in tail if any(
        k in ln for k in ("STOP", "ERROR", "Error", "error", "Traceback",
                          "no layout", "SystemExit", "WARN"))] or tail[-2:]
    code = meta.get("exit_code")
    hint = ""
    if "no layout" in " ".join(interesting) or "history-csv" in " ".join(interesting):
        hint = (" — دلیل: فایل layout.json یا CSV ماهانهٔ M1 برای این نماد پیدا نشد "
                "(ExportSymbolsM1.mq5).")
    elif code not in (None, 0):
        hint = f" — خروج با کد {code}."
    return (" | ".join(ln[:150] for ln in interesting) + hint).strip(" |") or "reason unknown"


def _engine_stop_file(root: Path, state_subdir: str) -> Path:
    return Path(root) / "champions-offline" / state_subdir / "STOP"


def _start_engines_with_retry(supervisor: "ProcessSupervisor", root: Path, *,
                              dry_run: bool, log, max_attempts: int = 3,
                              sleep_fn=time.sleep, monotonic_fn=time.monotonic) -> dict[str, Any]:
    """Start the engines that are not running yet; retry the ones that die.

    A STOP file means "user stopped this on purpose": that symbol stays off and
    is reported, never silently restarted. An engine that exits during its own
    startup window (EA flapped, MT5 not ready) is retried.
    """
    root = Path(root)
    engines = {eng["worker"]: eng for eng in supervisor._CHAMPION_ENGINES}
    wanted, blocked = [], {}
    for worker, eng in engines.items():
        if _engine_stop_file(root, eng["state_subdir"]).exists():
            blocked[worker] = "STOP file present (stopped on purpose)"
        else:
            wanted.append(worker)
    if blocked:
        log("STOP file found for: " + ", ".join(sorted(blocked))
            + " -> those stay stopped (delete the STOP file to re-arm)")
    for worker, reason in blocked.items():
        supervisor._note_autostart(state="partial", message=reason,
                                   engines={**supervisor.autostart.get("engines", {}),
                                            worker: {"state": "blocked", "detail": reason}})

    started: dict[str, Any] = {}
    for attempt in range(1, max_attempts + 1):
        res = supervisor._start_champion(dry_run=dry_run, only=wanted)
        for worker, r in (res.get("workers") or {}).items():
            started[worker] = r
        running = []
        for worker in wanted:
            w = (supervisor.status().get("workers") or {}).get(worker) or {}
            if w.get("running"):
                running.append(worker)
        pending = [w for w in wanted if w not in running]
        # A worker that never even got a PID has failed already — do not spend
        # the whole settle window waiting for it (the full window is only for
        # processes that are alive and warming up).
        failed_now = [w for w in pending
                      if (started.get(w) or {}).get("ok") is False]
        if failed_now:
            log("start refused: " + ", ".join(
                f"{w} ({_explain_start(supervisor, w, started.get(w) or {})})"
                for w in failed_now))
            pending = failed_now
        # Watch our own children for the whole startup window: the champion
        # trader computes/loads its layout and warms up 4999 M1 bars before it
        # prints LIVE, which took ~10 s on the user's machine and must not be
        # mistaken for a crash.
        deadline = monotonic_fn() + AUTOSTART_SETTLE_SECONDS
        while pending and monotonic_fn() < deadline:
            sleep_fn(1.0)
            pending = [w for w in pending
                       if not (supervisor.status().get("workers") or {}).get(w, {}).get("running")]
        if not pending:
            return {"ok": True, "running": running, "blocked": blocked,
                    "attempts": attempt, "results": started}
        log(f"engines not up yet after attempt {attempt}: {', '.join(pending)}")
        if attempt < max_attempts:
            sleep_fn(10.0)
    return {"ok": False, "running": [w for w in wanted
                                     if (supervisor.status().get("workers") or {}).get(w, {}).get("running")],
            "pending": pending, "blocked": blocked, "results": started}


def autostart_engines(supervisor: "ProcessSupervisor", root: Path, *,
                      dry_run: bool = False, wait_seconds: float = 1800.0,
                      poll_seconds: float = 5.0, max_attempts: int = 3,
                      status_fn=None, log=None,
                      sleep_fn=time.sleep,
                      monotonic_fn=time.monotonic) -> dict[str, Any]:
    """Boot autostart: bring ALL FOUR champion engines up with the Studio.

    The Studio is useless until the engines run, so opening it must not leave
    that to a click. Order of the checks: an engine that is already running is
    left alone, a STOP file keeps that symbol stopped (on purpose), and only
    then does the EA have to answer — MT5 may still be starting after a reboot,
    so the wait is long and visible instead of a silent failure.
    """
    log = log or (lambda msg: print(f"[STUDIO][autostart] {msg}", flush=True))
    root = Path(root)
    running = [w for w, v in (supervisor.status().get("workers") or {}).items()
               if v.get("running") and w in {e["worker"] for e in supervisor._CHAMPION_ENGINES}]
    if len(running) == len(supervisor._CHAMPION_ENGINES):
        log("all four engines are already running")
        supervisor._note_autostart(state="done", message="همهٔ موتورها از قبل روشن بودند",
                                   engines={w: {"state": "already-running"} for w in running})
        return {"ok": True, "already": running}

    supervisor._note_autostart(state="waiting", message="در انتظار اتصال EA…")
    status_fn = status_fn or _champion_ea_status
    from trade_mcp import broker_clock as bc
    closed = False
    deadline = monotonic_fn() + float(wait_seconds)
    last_hint = 0.0
    while True:
        try:
            connected = bool((status_fn() or {}).get("ea_connected"))
        except Exception:
            connected = False
        if connected:
            break
        # "Wait for the EA" was only half an answer: when the terminal was
        # closed, nothing opened it and the engines stayed down (2026-12-11).
        bc.ensure_terminal_if_closed()
        if monotonic_fn() >= deadline:
            log(f"EA not connected after {wait_seconds:.0f}s -> engines NOT started; "
                "the Studio keeps retrying in the background once the EA appears")
            supervisor._note_autostart(
                state="waiting", message=(
                    f"EA بعد از {wait_seconds:.0f} ثانیه وصل نشد؛ موتورها روشن نشدند. "
                    "استودیو خودش دوباره تلاش می‌کند — MT5 و TradeMCPFile را چک کن."))
            return {"ok": False, "error": "EA not connected in time"}
        if monotonic_fn() - last_hint > 60:
            last_hint = monotonic_fn()
            log("waiting for the TradeMCPFile EA (MT5 open, EA on a chart, "
                "Algo Trading ON)…")
            supervisor._note_autostart(
                state="waiting",
                message="MT5/EA آماده نیست؛ موتورها به‌محض اتصال EA روشن می‌شوند.")
        closed_any = [w for w, v in (supervisor.status().get("workers") or {}).items()
                      if w in {e["worker"] for e in supervisor._CHAMPION_ENGINES} and v.get("running")]
        if len(closed_any) == len(supervisor._CHAMPION_ENGINES):
            break
        sleep_fn(float(poll_seconds))

    res = _start_engines_with_retry(supervisor, root, dry_run=dry_run, log=log,
                                    max_attempts=max_attempts,
                                    sleep_fn=sleep_fn, monotonic_fn=monotonic_fn)
    live = supervisor.status().get("workers") or {}
    all_workers = [e["worker"] for e in supervisor._CHAMPION_ENGINES]
    wanted = [w for w in all_workers if w not in (res.get("blocked") or {})]
    engines_report: dict[str, Any] = {}
    for worker in all_workers:
        w = live.get(worker) or {}
        engines_report[worker] = {"state": "running"} if w.get("running") else {"state": "stopped"}
    for w, reason in (res.get("blocked") or {}).items():
        engines_report[w] = {"state": "blocked", "detail": reason}
    really_up = [w for w in res.get("running", []) if (live.get(w) or {}).get("running")]
    # Anyone the supervisor refused at start (missing layout file, layout-only,
    # EA error...) never becomes "running": explain it instead of claiming 4/4.
    not_up = [w for w in wanted if w not in really_up]
    if not not_up:
        supervisor._note_autostart(
            state="done" if not res.get("blocked") else "partial",
            message=(f"{len(really_up)} موتور روشن شد"
                     + (f"؛ {', '.join(sorted(res['blocked']))} به‌خاطر STOP روشن نشد"
                        if res.get("blocked") else "")),
            engines=engines_report)
        log(f"engines up: {', '.join(really_up)}")
        return {"ok": True, "running": really_up, "blocked": res.get("blocked")}
    reasons = {}
    for worker in not_up:
        reasons[worker] = _explain_start(supervisor, worker, started.get(worker) or {})
        engines_report[worker] = {"state": "failed", "detail": reasons[worker]}
        log(f"{worker} did not stay up: {reasons[worker]}")
    detail = "; ".join(f"{w}: {r}" for w, r in reasons.items())[:400]
    supervisor._note_autostart(
        state="failed" if not really_up else "partial",
        message=((f"{len(really_up)}/4 روشن — " if really_up else "")
                 + "بالا نیامد: " + detail),
        engines=engines_report)
    return {"ok": False, "pending": not_up, "blocked": res.get("blocked"),
            "reasons": reasons, "running": really_up}


def autostart_champion(supervisor: "ProcessSupervisor", root: Path, *,
                       dry_run: bool = False, wait_seconds: float = 1800.0,
                       **kw) -> dict[str, Any]:
    """Old name, kept for callers/tests: now starts every champion engine."""
    return autostart_engines(supervisor, root, dry_run=dry_run,
                             wait_seconds=wait_seconds, **kw)


def autostart_watchdog(supervisor: "ProcessSupervisor", root: Path, *,
                       dry_run: bool = False, interval: float = 60.0,
                       sleep_fn=time.sleep, status_fn=None) -> None:
    """Keep the engines alive after boot: if one dies, try to bring it back.

    Never resurrects a symbol the user stopped (STOP file). Runs forever in a
    daemon thread; the Studio shutting down stops it.
    """
    log = lambda msg: print(f"[STUDIO][watchdog] {msg}", flush=True)  # noqa: E731
    status_fn = status_fn or _champion_ea_status
    while True:
        sleep_fn(max(10.0, float(interval)))
        try:
            st = supervisor.status().get("workers") or {}
            wanted = [e["worker"] for e in supervisor._CHAMPION_ENGINES
                      if not _engine_stop_file(root, e["state_subdir"]).exists()]
            down = [w for w in wanted if not (st.get(w) or {}).get("running")]
            if not down:
                continue
            try:
                connected = bool((status_fn() or {}).get("ea_connected"))
            except Exception:
                connected = False
            if not connected:
                continue  # the EA is the blocker; do not thrash the engines
            log(f"engine(s) down: {', '.join(down)} -> restarting")
            res = supervisor._start_champion(dry_run=dry_run, only=down)
            for worker, r in (res.get("workers") or {}).items():
                if not r.get("ok"):
                    log(f"{worker}: {r.get('error')}")
            supervisor._note_autostart(state="partial",
                                       message=f"watchdog: {', '.join(down)} دوباره استارت شد",
                                       engines=supervisor.autostart.get("engines", {}))
        except Exception as exc:  # noqa: BLE001 - the watchdog must never die
            log(f"watchdog error: {exc}")



class StudioDataReader:
    """Aggregates live Gold Demo, Multi-Symbol Paper, Order Logs, MT5 History, and Tick Charts."""

    def __init__(self, root: Path, *, enable_mt5_history: bool = True) -> None:
        self.root = root.resolve()
        self.studio_build = studio_build_label(self.root)
        self.reports_dir = self.root / "reports" / "paper_live"
        self.logs_dir = self.root / "logs"
        self.paper_closes = paper_closes.PaperCloseHistory(self.logs_dir)
        self.broker_history = BrokerDayHistory(self.root)
        self._journals = {name: TradeJournal(self.logs_dir / (name + "_trades.jsonl"))
                          for name in ("gold_demo_v5", "gold_paper_v5", "multi_symbol_aw_v5")}
        self.enable_mt5_history = bool(enable_mt5_history)
        self._m1_lock = threading.Lock()
        # path_str -> {"offset": int, "m1": dict[int, list[float]]}
        # Each m1 bucket is [open, high, low, close, tick_count]
        self._m1_cache: dict[str, dict[str, Any]] = {}
        self._mt5_lock = threading.Lock()
        # (sym_upper, tf_key) -> (fetched_mono, dict[bucket_ts, [o, h, l, c, vol]])
        self._mt5_candles_cache: dict[tuple[str, str], tuple[float, dict[int, list[float]]]] = {}
        self._mt5_backoff_until: float = 0.0
        self._mt5_last_error: str = ""
        self._file_lock = threading.Lock()
        self._file_client: Any = None
        self._file_client_retry_after: float = 0.0
        self._tick_cache: dict[str, tuple[float, dict[str, float]]] = {}
        self._excursions = ExcursionIndex()
        self._replay_lock = threading.Lock()
        # (sym_upper, risk_key) -> {"sig": tuple, "ts": float, "trades": list, "ticks": int}
        self._replay_cache: dict[tuple[str, str, str], dict[str, Any]] = {}


    # ------------------------------------------------- EA file-bridge feed
    def _file_bridge_client(self, symbol: str):
        """MT5 client over the TradeMCPFile EA file bridge, or None.

        This is the fallback data channel for machines where the
        terminal's native MCP server is unavailable (no token / 401):
        the EA bridge demonstrably answers account/tick/rates there.
        """
        if self._file_client is not None:
            return self._file_client
        if time.monotonic() < self._file_client_retry_after:
            return None
        with self._file_lock:
            if self._file_client is not None:
                return self._file_client
            try:
                fd = (os.environ.get("TRADE_MCP_FILES_DIR")
                      or os.environ.get("FILES_DIR") or "").strip()
                if not fd:
                    from trade_mcp.config import Config, load_dotenv

                    load_dotenv(self.root / ".env")
                    fd = (Config.from_env().files_dir or "").strip()
                if not fd:
                    from trade_mcp.bridge.file import discover_files_dirs

                    found = discover_files_dirs()
                    fd = str(found[0]) if found else ""
                if not fd:
                    self._file_client_retry_after = time.monotonic() + 30.0
                    return None
                from trade_mcp.bridge.client import MT5
                from trade_mcp.bridge.file import FileBridge

                bridge = FileBridge(fd)
                bridge.ensure_dirs()
                self._file_client = MT5(bridge, default_symbol=symbol)
                return self._file_client
            except Exception:
                self._file_client_retry_after = time.monotonic() + 30.0
                return None

    def _bridge_tick(self, symbol: str) -> dict[str, float]:
        # Only the four symbols in Studio scope are asked from the EA. Every
        # other watch-list symbol used to send a tick request each cycle; the
        # EA answered them late and the answers piled up in MQL5/Files.
        if symbol not in STUDIO_BRIDGE_SYMBOLS:
            return {}
        now_m = time.monotonic()
        hit = self._tick_cache.get(symbol)
        if hit is not None and (now_m - hit[0]) < 5.0:
            return hit[1]
        out: dict[str, float] = {}
        mt5 = self._file_bridge_client(symbol)
        if mt5 is not None:
            try:
                t = mt5.tick(symbol) or {}
                bid = _safe_float(t.get("bid"), 0.0)
                ask = _safe_float(t.get("ask"), 0.0)
                if bid > 0.0:
                    out = {"bid": bid, "ask": ask if ask >= bid else bid}
            except Exception:
                out = {}
        self._tick_cache[symbol] = (now_m, out)
        return out

    def _file_candles(self, symbol: str, tf_key: str,
                      limit: int) -> dict[int, list[float]]:
        mt5 = self._file_bridge_client(symbol)
        if mt5 is None:
            return {}
        tf_sec = CANDLE_TIMEFRAMES.get(tf_key, 300)
        bars_map: dict[int, list[float]] = {}
        rows = mt5.candles(symbol, timeframe=tf_key,
                           count=min(max(limit, 300), 600))
        for r in rows or []:
            if not isinstance(r, dict):
                continue
            t_raw = int(_safe_float(r.get("time_chart", r.get("time")), 0.0))
            op = _safe_float(r.get("open"), 0.0)
            hi = _safe_float(r.get("high"), 0.0)
            lo = _safe_float(r.get("low"), 0.0)
            cl = _safe_float(r.get("close"), 0.0)
            vol = _safe_float(r.get("tick_volume"), 1.0)
            if t_raw <= 0 or op <= 0.0 or cl <= 0.0:
                continue
            tb = (t_raw // tf_sec) * tf_sec
            bars_map[tb] = [op, max(op, hi, lo, cl), min(op, hi, lo, cl),
                            cl, max(1.0, vol)]
        return bars_map

    def _fetch_mt5_candles(self, symbol: str, tf_key: str, limit: int) -> dict[int, list[float]]:
        """Best-effort read-only historical OHLC bar fetch from local MT5 Bridge (cached, non-blocking).

        Allows Candlestick charts to immediately show prior hours/days (e.g. Monday 01:00..09:20)
        even when the local tick recorder was off. Silently returns {} if MT5 is offline or disabled.
        """
        if not self.enable_mt5_history:
            return {}
        now_m = time.monotonic()
        tf_sec = CANDLE_TIMEFRAMES.get(tf_key, 300)
        ttl = 25.0 if tf_sec <= 300 else 60.0
        ckey = (symbol.upper(), tf_key)

        with self._mt5_lock:
            cached = self._mt5_candles_cache.get(ckey)
            if cached is not None and (now_m - cached[0]) < ttl:
                return dict(cached[1])
            if now_m < self._mt5_backoff_until:
                return dict(cached[1]) if cached is not None else {}

        bridge = None
        bars_map: dict[int, list[float]] = {}
        try:
            from trade_mcp.bridge.client import MT5
            from trade_mcp.bridge.native import NativeBridge
            from trade_mcp.config import Config, load_dotenv

            load_dotenv(self.root / ".env")
            cfg = Config.from_env()
            host_only = (urlparse(cfg.mcp_url).hostname or "").strip().lower()
            if not cfg.mcp_url or host_only not in ("127.0.0.1", "localhost", "::1"):
                return {}
            rows = []
            if cfg.mcp_token:
                bridge = NativeBridge(
                    url=cfg.mcp_url,
                    token=cfg.mcp_token,
                    timeout=8.0,
                    default_symbol=symbol,
                )
                mt5 = MT5(bridge, default_symbol=symbol)
                rows = mt5.candles(symbol, timeframe=tf_key, count=min(max(limit, 300), 600))
            for r in rows or []:
                if not isinstance(r, dict):
                    continue
                t_raw = int(_safe_float(r.get("time_chart", r.get("time")), 0.0))
                op = _safe_float(r.get("open"), 0.0)
                hi = _safe_float(r.get("high"), 0.0)
                lo = _safe_float(r.get("low"), 0.0)
                cl = _safe_float(r.get("close"), 0.0)
                vol = _safe_float(r.get("tick_volume"), 1.0)
                if t_raw <= 0 or op <= 0.0 or cl <= 0.0:
                    continue
                tb = (t_raw // tf_sec) * tf_sec
                bars_map[tb] = [op, max(op, hi, lo, cl), min(op, hi, lo, cl), cl, max(1.0, vol)]
            if not bars_map:
                bars_map = self._file_candles(symbol, tf_key, limit)
            if bars_map:
                with self._mt5_lock:
                    self._mt5_last_error = ""
                    self._mt5_candles_cache[ckey] = (time.monotonic(), bars_map)
                    if len(self._mt5_candles_cache) > 64:
                        oldest = next(iter(self._mt5_candles_cache))
                        if oldest != ckey:
                            self._mt5_candles_cache.pop(oldest, None)
            return dict(bars_map)
        except Exception as exc:
            with self._mt5_lock:
                self._mt5_last_error = f"{type(exc).__name__}: {exc}"
                self._mt5_backoff_until = time.monotonic() + 15.0
                cached = self._mt5_candles_cache.get(ckey)
                return dict(cached[1]) if cached is not None else {}
        finally:
            if bridge is not None:
                with contextlib.suppress(Exception):
                    bridge.close()

    def _gold_tail_moves(self) -> tuple[float, float]:
        """Compute live (move_60s, move_5m) from Gold's newest tick file tail for live V5 Radar."""
        p = _latest_tick_file(self.logs_dir, "XAUUSD_i")
        if p is None:
            return 0.0, 0.0
        rows = _tail_jsonl(p, max_lines=600, max_bytes=131_072)
        pts: list[tuple[float, float]] = []
        for r in rows:
            ts = _safe_float(r.get("ts"), 0.0)
            b = _safe_float(r.get("bid"), 0.0)
            a = _safe_float(r.get("ask"), 0.0)
            if ts > 0.0 and b > 0.0 and a >= b:
                pts.append((ts, 0.5 * (b + a)))
        if len(pts) < 2:
            return 0.0, 0.0
        t_now, p_now = pts[-1]

        def _mv(win: float) -> float:
            cut = t_now - win
            ref = pts[0][1]
            for ts, px in reversed(pts):
                ref = px
                if ts <= cut:
                    break
            return round(p_now - ref, 3)

        return _mv(60.0), _mv(300.0)

    def _read_latest_snapshot(self, filename: str) -> dict[str, Any] | None:
        """Read the newest valid JSON snapshot across reports/paper_live and healthy fallback state dirs."""
        candidates = [self.reports_dir / filename, *studio_state_fallback_paths(self.root, filename)]
        best_data: dict[str, Any] | None = None
        best_mtime = -1.0
        for p in candidates:
            d = _read_json(p)
            if d is None:
                continue
            mt = _safe_mtime(p)
            if best_data is None or mt >= best_mtime:
                best_data = d
                best_mtime = mt
        return best_data

    def _load_gold_snapshot(self) -> tuple[str, dict[str, Any] | None]:
        # Strictly load ONLY V5 reports — never pollute the V5 Studio with obsolete V2/V3/V4 files
        demo_data = self._read_latest_snapshot("gold_demo_v5_live.json")
        if demo_data is not None and str(demo_data.get("engine_version", "v5")).lower() == "v5":
            return "demo", demo_data
        for name in ("all_weather_live_v5.json", "all_weather_live_r2x.json", "all_weather_live.json"):
            d = self._read_latest_snapshot(name)
            if d is None:
                continue
            acct = d.get("account") or {}
            port = str(acct.get("portfolio") or "").upper()
            eng_ver = str(d.get("engine_version") or "").lower()
            if "V5" in port or eng_ver == "v5":
                return "paper_v5", d
        return "none", None

    def _load_multi_snapshot(self, session: str | None = None) -> dict[str, Any] | None:
        snapshots = []
        for name in ("multi_symbol_aw_v5_live.json", "multi_symbol_aw_v5_live_r2x.json"):
            d = self._read_latest_snapshot(name)
            if d and ("v5" in str(d.get("schema")).lower() or str(d.get("engine_version")).lower() == "v5"):
                snapshots.append(d)
        return max(snapshots, default=None, key=lambda d: (
            bool(session and session == d.get("worker_session_id")), _parse_iso_ts(d.get("updated_utc")) or 0.0))

    def _load_scan_quotes(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for fname in ("alpari_wave_symbols_scan.json", "alpari_all_v5_scan.json"):
            scan = self._read_latest_snapshot(fname)
            if not scan:
                continue
            rows = scan.get("candidates") or scan.get("ranked_results") or scan.get("symbols") or scan.get("top") or []
            if isinstance(rows, list):
                for r in rows:
                    if isinstance(r, dict) and r.get("symbol"):
                        px = _safe_float(r.get("bid", r.get("price", 0.0)), 0.0)
                        if px > 0.0:
                            out[str(r["symbol"])] = px
        return out

    def build_state(self, supervisor: ProcessSupervisor | None = None, *, _for_curve: bool = False) -> dict[str, Any]:
        now_ts = time.time()
        gold_source, gold_raw = self._load_gold_snapshot()
        gold_session = _live_session(self.root, "gold_demo")
        paper_session = _live_session(self.root, "multi_paper")
        multi_raw = self._load_multi_snapshot(paper_session)
        paper_running = bool(paper_session and multi_raw and multi_raw.get("worker_session_id") == paper_session
                             and multi_raw.get("mode") == "live")
        scan_quotes = self._load_scan_quotes()
        gold_orders = _tail_jsonl(self.logs_dir / "gold_demo_v5_orders.jsonl", max_lines=80)
        # Map ticket -> OPEN timestamp so open positions can be pinned on charts
        gold_open_ts: dict[int, float] = {}
        for _row in gold_orders:
            if not isinstance(_row, dict):
                continue
            if "OPEN" not in str(_row.get("action") or ""):
                continue
            try:
                _tk = int(_row.get("ticket"))
            except (TypeError, ValueError):
                continue
            _ts = _parse_iso_ts(_row.get("opened_ts"))
            if _ts is not None:
                gold_open_ts[_tk] = _ts
        gold_trades = _unique_strategy_rows(
            self._journals["gold_demo_v5"].read() + self._journals["gold_paper_v5"].read()
            + list((gold_raw or {}).get("recent_trades") or []), "XAUUSD_i")
        multi_trades = _unique_strategy_rows(self._journals["multi_symbol_aw_v5"].read())
        now_utc = datetime.fromtimestamp(now_ts, timezone.utc)
        today_utc = now_utc.date().isoformat()
        today_by_sym: dict[str, tuple[int, float]] = {}
        for tr in gold_trades + multi_trades:
            if _ledger_utc(tr)[:10] == today_utc:
                sym = tr["symbol"]
                count, pnl = today_by_sym.get(sym, (0, 0.0))
                today_by_sym[sym] = count + 1, round(pnl + _strategy_pnl(tr), 2)

        # 1) Gold summary
        gold_tick = _symbol_tick_stats(self.logs_dir, "XAUUSD_i", now_ts=now_ts)
        gold_open: list[dict[str, Any]] = []
        gold_saved_tickets: list[dict[str, Any]] = []
        saved_paper_positions: list[dict[str, Any]] = []
        gold_stopped = True
        sh = (gold_raw or {}).get("strategy_shadow") or {}
        ls = (gold_raw or {}).get("live_state") or {}
        broker_day = {"status": "unavailable", "deals": None, "net_usd": None}
        gold_pnl = 0.0
        gold_balance = 0.0
        gold_equity = 0.0
        gold_bid = gold_tick["last_bid"] or scan_quotes.get("XAUUSD_i", 0.0)
        gold_ask = gold_tick["last_ask"] or gold_bid
        gold_trades_cnt = 0
        gold_mode_label = "V5 READY"
        gold_login = None
        gold_server = ""
        gold_updated = None
        gold_orders_filled = 0
        gold_daily_halted = False
        gold_risk_mult = 1.0

        if gold_source == "demo" and gold_raw is not None:
            da = gold_raw.get("demo_account") or {}
            gold_mode_label = "DRY-RUN" if gold_raw.get("dry_run") else "MT5 DEMO LIVE"
            gold_stopped = (gold_raw.get("mode") not in ("demo_live", "dry_run")
                            or not gold_session or gold_raw.get("worker_session_id") != gold_session)
            if gold_stopped:
                gold_mode_label = "DRY-RUN SNAPSHOT" if gold_raw.get("dry_run") else "DEMO STOPPED"
                if str(gold_raw.get("mode", "")).startswith("mock"):
                    gold_mode_label = "MOCK SNAPSHOT"
            gold_login = da.get("login")
            gold_server = str(da.get("server") or "")
            gold_balance = round(_safe_float(da.get("balance_usd"), 0.0), 2)
            gold_equity = round(_safe_float(da.get("equity_usd"), gold_balance), 2)
            gold_pnl = round(_safe_float(da.get("session_pnl_usd"), 0.0), 2)
            gold_trades_cnt = gold_orders_filled = int(gold_raw.get("orders_filled") or 0)
            if (self.enable_mt5_history and not gold_stopped and gold_raw.get("dry_run") is False
                    and gold_session and gold_login and gold_server):
                broker_day = self.broker_history.get(gold_session, str(gold_login), gold_server, now_utc)
            elif self.enable_mt5_history and gold_stopped:
                # The champion workers are what run on this machine, and they
                # start no V5 "gold_demo" report, so this branch used to stay
                # "unavailable" forever while the EA answered every ping
                # (2026-12-11 report). Ask the file bridge for today's deals.
                broker_day = self.broker_history.get("champion", str(gold_login or "?"),
                                                     gold_server or "?", now_utc)
            gold_daily_halted = bool(gold_raw.get("daily_loss_halted", False))
            gold_risk_mult = _safe_float(gold_raw.get("risk_multiplier"), 1.0)
            gold_updated = gold_raw.get("updated_utc")
            if _safe_float(ls.get("bid"), 0.0) > 0.0:
                gold_bid = _safe_float(ls.get("bid"), gold_bid)
                gold_ask = _safe_float(ls.get("ask"), gold_ask)
            for t in gold_raw.get("open_tickets") or []:
                if isinstance(t, dict):
                    _side = str(t.get("side", "")).upper()
                    _vol = _safe_float(t.get("volume"), 0.0)
                    _entry = _safe_float(t.get("open_price"), 0.0)
                    try:
                        _ticket_i = int(t.get("ticket"))
                    except (TypeError, ValueError):
                        _ticket_i = None
                    # XAUUSD contract = 100 oz per lot; exit side uses bid for BUY, ask for SELL
                    _px_now = gold_bid if _side == "BUY" else gold_ask
                    _pnl_f = None
                    if _entry > 0.0 and _vol > 0.0 and _px_now > 0.0:
                        _diff = (_px_now - _entry) if _side == "BUY" else (_entry - _px_now)
                        _pnl_f = round(_diff * _vol * 100.0, 2)
                    ticket_row = {
                        "symbol": "XAUUSD_i",
                        "venue": "DRY-RUN" if gold_raw.get("dry_run") else "MT5 DEMO",
                        "ticket": t.get("ticket"),
                        "side": _side,
                        "volume": _vol,
                        "entry": _entry,
                        "sl": _safe_float(t.get("sl"), 0.0),
                        "engine": str(t.get("engine") or ""),
                        "pnl_usd": _pnl_f,
                        "open_ts": _parse_iso_ts(t.get("opened_ts")) or gold_open_ts.get(_ticket_i),
                    }
                    if gold_stopped:
                        # A stopped worker is not monitoring these broker tickets.
                        # Preserve the evidence, but never present it as a live,
                        # currently managed Studio position.
                        ticket_row["snapshot_only"] = True
                        gold_saved_tickets.append(ticket_row)
                    else:
                        gold_open.append(ticket_row)
        elif gold_source == "paper_v5" and gold_raw is not None:
            acct = gold_raw.get("account") or {}
            ls = gold_raw.get("live_state") or {}
            gold_mode_label = "V5 PAPER SNAPSHOT"
            gold_balance = round(_safe_float(acct.get("balance_usd"), 1000.0), 2)
            gold_equity = round(_safe_float(acct.get("equity_usd"), gold_balance), 2)
            gold_pnl = round(_account_realized_pnl(acct), 2)
            gold_trades_cnt = int(acct.get("trades_count") or 0)
            gold_risk_mult = _safe_float(acct.get("risk_multiplier"), 1.0)
            gold_updated = gold_raw.get("updated_utc")
            if _safe_float(ls.get("bid"), 0.0) > 0.0:
                gold_bid = _safe_float(ls.get("bid"), gold_bid)
                gold_ask = _safe_float(ls.get("ask"), gold_ask)
            for p in gold_raw.get("open_positions") or []:
                if isinstance(p, dict):
                    saved_paper_positions.append({
                        "snapshot_only": True, "updated_utc": gold_updated,
                        "symbol": "XAUUSD_i",
                        "venue": "PAPER",
                        "ticket": None,
                        "side": str(p.get("side", "")).upper(),
                        "volume": _safe_float(p.get("volume"), 0.0),
                        "entry": _safe_float(p.get("avg_entry"), 0.0),
                        "sl": _safe_float(p.get("stop"), 0.0),
                        "engine": str(p.get("engine_label") or p.get("engine") or ""),
                        "pnl_usd": round(_safe_float(p.get("pnl_usd"), 0.0), 2),
                        "open_ts": _parse_iso_ts(p.get("opened_utc")),
                    })

        # Champion-only machine: no V5 gold_demo report exists, but the
        # champion engines trade through the same EA. Ask it for today's
        # Gold deals instead of printing "unavailable" forever.
        if (self.enable_mt5_history and gold_source != "demo"
                and broker_day.get("status") == "unavailable"):
            broker_day = self.broker_history.get("champion", str(gold_login or "?"),
                                                gold_server or "?", now_utc)

        # Live quote/account via the EA file bridge when no worker
        # snapshot provides them (native MCP unavailable).
        if gold_balance <= 0.0 or gold_bid <= 0.0:
            if gold_bid <= 0.0:
                _bt = self._bridge_tick("XAUUSD_i")
                if _bt:
                    gold_bid = _bt["bid"]
                    gold_ask = _bt["ask"]
            if gold_balance <= 0.0:
                _fb = self._file_bridge_client("XAUUSD_i")
                if _fb is not None:
                    try:
                        _ac = _fb.account_info() or {}
                        gold_balance = round(_safe_float(_ac.get("balance"), 0.0), 2)
                        gold_equity = round(_safe_float(_ac.get("equity"), gold_balance), 2)
                        gold_login = _ac.get("login") or gold_login
                        gold_server = str(_ac.get("server") or gold_server)
                    except Exception:
                        pass
                if gold_balance <= 0.0:
                    # No V5 report (the champion workers write none) and the
                    # account_info round-trip can fail while the EA is still
                    # writing its heartbeat every second. status.json carries the
                    # same login/balance/equity, so read it before printing
                    # "$0.00" — a zero that is not the account's zero is a lie
                    # (2026-12-23: the Gold row said $0.00 while the broker held
                    # $2323.24).
                    try:
                        from trade_mcp import broker_clock as _bc

                        _fd = _bc.resolve_files_dir(self.root)
                        _st = _bc.read_status(_fd) if _fd else {}
                        if _st:
                            gold_balance = round(_safe_float(_st.get("balance"), 0.0), 2)
                            gold_equity = round(_safe_float(_st.get("equity"), gold_balance), 2)
                            gold_login = _st.get("login") or gold_login
                            gold_server = str(_st.get("server") or gold_server)
                    except Exception:
                        pass

        # 1b) Champion positions the BROKER says are still open (any of the four
        # champion symbols). Cached: a 5 s poll must not hammer the EA.
        champion_open_rows: list[dict[str, Any]] = []
        for _cp in champion_open_positions(self.root):
            champion_open_rows.append({
                "symbol": _cp.get("symbol"),
                "venue": "MT5 DEMO",
                "ticket": _cp.get("ticket"),
                "side": str(_cp.get("side") or "").upper(),
                "volume": _safe_float(_cp.get("volume"), 0.0),
                "entry": _safe_float(_cp.get("price_open"), 0.0),
                "sl": _safe_float(_cp.get("sl"), 0.0),
                "engine": str(_cp.get("comment") or ""),
                "pnl_usd": _safe_float(_cp.get("profit"), 0.0),
                "open_ts": _parse_iso_ts(_cp.get("opened_utc")),
                "age_hours": _cp.get("age_hours"),
                "champion": True,
            })

        # 2) All non-Gold PAPER symbols (proven + watchlist).
        multi_symbols_map = (multi_raw or {}).get("symbols") or {}
        multi_open: list[dict[str, Any]] = []
        proven_pnl = 0.0
        all_non_gold_pnl = 0.0
        non_gold_trades = 0
        recording_symbols_count = 1 if gold_tick["recording_active"] else 0

        g_m60, g_m5 = self._gold_tail_moves() if gold_tick["recording_active"] else (0.0, 0.0)
        g_pct = min(100, int(round(max(abs(g_m60) / 6.0, abs(g_m5) / 8.0) * 100.0)))
        gold_radar = {
            "status": "IN_TRADE" if gold_open else ("SCANNING" if gold_tick["recording_active"] else "IDLE"),
            "window_label": "60s",
            "move_primary": g_m60,
            "need_primary": 6.0,
            "move_60s": g_m60,
            "need_60s": 6.0,
            "move_5m": g_m5,
            "need_5m": 8.0,
            "live_spread": round(max(0.0, gold_ask - gold_bid), 2),
            "ref_spread": 0.40,
            "pct_to_trigger": g_pct,
        }
        g_entry = _entry_state(session=gold_session, matched=not gold_stopped, monitored=True,
                               updated=gold_updated, now=now_ts, data=ls, seeded=sh.get("seeded_m1_bars"),
                               radar=(sh.get("radar") or {}).get("entry_status", gold_radar["status"]))
        g_entry["engine_detail"] = (sh.get("radar") or {}).get("headline") if not gold_stopped else None
        gold_display_price = gold_bid
        if gold_session and (gold_stopped or g_entry["status"] in ("FEED_ERROR", "NO_QUOTE", "REPORT_STALE", "QUOTE_STALE")
                             or not ls.get("bid")):
            gold_display_price = None
        if not gold_stopped and g_entry["status"] == "IN_TRADE" and not gold_open:
            g_entry["status"] = "SHADOW_ONLY"
        if not gold_stopped and gold_daily_halted:
            g_entry["status"] = "GUARD_ERROR" if (gold_raw.get("daily_guard") or {}).get("error") else "DAILY_LOSS_HALT"
        elif not gold_stopped and gold_raw.get("trade_permitted") is False and not gold_raw.get("dry_run"):
            g_entry["status"] = "TRADE_DISABLED"
        if not gold_stopped:
            gold_radar["status"] = g_entry["status"]
        board: list[dict[str, Any]] = [
            {
                "symbol": "XAUUSD_i",
                "name": "Gold · session",
                "role": "DEMO",
                "mode": gold_mode_label,
                "price": gold_display_price,
                "trades": gold_trades_cnt,
                "open_count": len(gold_open),
                "pnl_usd": gold_pnl,
                "recording_active": gold_tick["recording_active"],
                "log_file": gold_tick["file"],
                "log_size_kb": gold_tick["size_kb"],
                "sparkline": gold_tick["sparkline"],
                "radar": gold_radar,
                "entry_state": g_entry,
                "vel": round(gold_tick.get("vel", 0.0), 6),
                "accel": round(gold_tick.get("accel", 0.0), 6),
                "slope_pct_min": round(gold_tick.get("slope_pct_min", 0.0), 5),
            }
        ]

        for sym, nice_name, default_role in ALL_STUDIO_SYMBOLS[1:]:
            tstat = _symbol_tick_stats(self.logs_dir, sym, now_ts=now_ts)
            if tstat["recording_active"]:
                recording_symbols_count += 1
            sdata = multi_symbols_map.get(sym) if isinstance(multi_symbols_map, dict) else None
            acct = (sdata or {}).get("account") or {}
            q = (sdata or {}).get("quote") or {}
            meta = (sdata or {}).get("meta") or {}
            price = _safe_float(q.get("bid"), tstat["last_bid"]) or scan_quotes.get(sym, 0.0)
            if not price:
                price = self._bridge_tick(sym).get("bid", 0.0)
            session_cnt = int(acct.get("trades_count") or 0)
            session_realized = _account_realized_pnl(acct)
            floating = _safe_float(acct.get("floating_pnl_usd"), 0.0)
            log_cnt, log_pnl = today_by_sym.get(sym, (0, 0.0))
            # Never smuggle yesterday's session closes into an identified UTC day.
            started_day = str((multi_raw or {}).get("started_utc") or "")[:10]
            if log_cnt > session_cnt or (started_day and started_day != today_utc):
                # Process restarted today (e.g. after power loss): restore today's persisted closed PnL
                tcnt = log_cnt
                pnl = round(log_pnl + floating, 2)
            else:
                tcnt = session_cnt
                pnl = round(session_realized + floating, 2)
            role_txt = str((sdata or {}).get("role") or default_role).upper()
            opens_here = (sdata or {}).get("open_positions") or []
            radar_raw = (sdata or {}).get("radar")
            if isinstance(radar_raw, dict) and radar_raw.get("status"):
                radar = radar_raw
            else:
                ps = _safe_float(meta.get("price_scale"), 0.0)
                sp_ref = _safe_float(meta.get("ref_spread"), 0.0)
                sp_live = _safe_float(q.get("spread"), 0.0)
                frz_skips = int(acct.get("frozen_ticks_skipped") or 0)
                st_fb = "IN_TRADE" if opens_here else ("MARKET_CLOSED" if frz_skips > 0 else ("SCANNING" if sdata is not None else "IDLE"))
                radar = {
                    "status": st_fb,
                    "move_60s": 0.0,
                    "need_60s": round(6.0 * ps, 4) if ps > 0 else 0.0,
                    "move_5m": 0.0,
                    "need_5m": round(8.0 * ps, 4) if ps > 0 else 0.0,
                    "live_spread": sp_live,
                    "ref_spread": sp_ref,
                    "pct_to_trigger": 0,
                }
            entry = _entry_state(session=paper_session, matched=paper_running, monitored=sdata is not None,
                                 updated=(multi_raw or {}).get("updated_utc"), now=now_ts, data=sdata or {},
                                 seeded=(sdata or {}).get("seeded_m1_bars"), radar=radar.get("status"))
            if "m5_ready" in radar and paper_running:
                entry["engine_detail"] = (f"M5 {radar.get('m5_trend', '')}" if radar["m5_ready"] else
                                          f"M5 WARM {radar.get('m5_bars')}/{radar.get('m5_bars_need')}")
            if paper_running and entry["status"] in ("NO_QUOTE", "QUOTE_STALE", "NOT_MONITORED", "REPORT_STALE"):
                # No fresh quote: never promote a calibration/scan/old tape price to live.
                price = None
                radar = {**radar, "status": entry["status"]}
            elif paper_running and (sdata or {}).get("initial_history_pending"):
                radar = {**radar, "status": "WARMUP"}
            for p in opens_here:
                if isinstance(p, dict):
                    multi_open.append({
                        "symbol": sym,
                        "venue": "PAPER",
                        "ticket": None,
                        "side": str(p.get("side", "")).upper(),
                        "volume": _safe_float(p.get("volume"), 0.0),
                        "entry": _safe_float(p.get("avg_entry"), 0.0),
                        "sl": _safe_float(p.get("stop"), 0.0),
                        "engine": str(p.get("engine_label") or p.get("engine") or ""),
                        "pnl_usd": round(_safe_float(p.get("pnl_usd"), 0.0), 2),
                        "open_ts": _parse_iso_ts(p.get("opened_utc")),
                    })
            if role_txt == "PROVEN":
                proven_pnl = round(proven_pnl + pnl, 2)
            all_non_gold_pnl = round(all_non_gold_pnl + pnl, 2)
            non_gold_trades += tcnt
            board.append({
                "symbol": sym,
                "name": nice_name,
                "role": role_txt,
                "mode": "PAPER LIVE" if paper_running else ("PAPER SNAPSHOT" if sdata is not None else "IDLE"),
                "price": price,
                "trades": tcnt,
                "open_count": len(opens_here),
                "pnl_usd": pnl,
                "recording_active": tstat["recording_active"],
                "log_file": tstat["file"],
                "log_size_kb": tstat["size_kb"],
                "sparkline": tstat["sparkline"],
                "radar": radar,
                "entry_state": entry,
                "vel": round(tstat.get("vel", 0.0), 6),
                "accel": round(tstat.get("accel", 0.0), 6),
                "slope_pct_min": round(tstat.get("slope_pct_min", 0.0), 5),
            })

        # 2b) The four champion symbols are the live demo account. Override the
        # paper-derived row with the champion engine's own state so the board
        # never says "موتور خاموش است" for an engine that is running.
        try:
            _champ_board = champion_board_rows(self.root, supervisor)
        except Exception:                                        # noqa: BLE001
            _champ_board = {}
        for row in board:
            _cb = _champ_board.get(str(row.get("symbol")))
            if not _cb:
                continue
            row["mode"] = _cb["mode"]
            row["running"] = _cb["running"]
            row["role"] = "DEMO"
            row["open_count"] = _cb["open_count"]
            row["trades"] = _cb["trades"]
            row["pnl_usd"] = _cb["pnl_usd"]
            row["radar"] = _cb["radar"]
            row["entry_state"] = _cb["entry_state"]
        # BRN_i is a champion symbol but not part of the V5 paper watchlist, so
        # the loop above never created a row for it and the "Champion Live
        # Board" showed only three of the four champion symbols. Add any
        # champion symbol that is missing.
        _have = {str(r.get("symbol")) for r in board}
        for spec in CHAMPION_ENGINE_SPECS:
            sym = str(spec["symbol"])
            if sym in _have:
                continue
            tstat = _symbol_tick_stats(self.logs_dir, sym, now_ts=now_ts)
            _cb = _champ_board.get(sym) or {}
            board.append({
                "symbol": sym,
                "name": spec["label"],
                "role": "DEMO",
                "mode": _cb.get("mode", "STOPPED"),
                "running": _cb.get("running", False),
                "price": tstat["last_bid"] or None,
                "trades": _cb.get("trades", 0),
                "open_count": _cb.get("open_count", 0),
                "pnl_usd": _cb.get("pnl_usd", 0.0),
                "recording_active": tstat["recording_active"],
                "log_file": tstat["file"],
                "log_size_kb": tstat["size_kb"],
                "sparkline": tstat["sparkline"],
                "radar": _cb.get("radar", {"status": "IDLE", "pct_to_trigger": 0}),
                "entry_state": _cb.get("entry_state", {"status": "NOT_MONITORED"}),
                "vel": round(tstat.get("vel", 0.0), 6),
                "accel": round(tstat.get("accel", 0.0), 6),
                "slope_pct_min": round(tstat.get("slope_pct_min", 0.0), 5),
            })

        # Time buckets for the champion's own closed mothers. The strip used to
        # show the paper journals (Gold shadow + 21 paper), a different
        # strategy than the four demo engines.
        try:
            from trade_mcp import champion_ledger as _cl
            _ct = _cl.champion_closed_roundtrips(self.root).get("trades") or []
        except Exception as _exc:                                # noqa: BLE001
            print(f"[STUDIO] champion closed round-trips failed: "
                  f"{type(_exc).__name__}: {_exc}", flush=True)
            _ct = []
        _ct_buckets = [{
            "net_pnl_usd": float(t.get("pnl_usd") or 0.0),
            # _compute_time_buckets reads the receipt time from recorded_utc
            "recorded_utc": (datetime.fromtimestamp(float(t["close_ts"]), tz=timezone.utc).isoformat()
                             if t.get("close_ts") else ""),
        } for t in _ct]

        # 3) Unified Activity Feed (Demo orders + Closed trades across all symbols)
        feed: list[dict[str, Any]] = []
        for row in gold_orders[-40:]:
            act = str(row.get("action") or "")
            feed.append({
                "ts_utc": str(row.get("ts_utc") or ""),
                "symbol": str(row.get("symbol") or "XAUUSD_i"),
                "venue": "MT5 DEMO" if not row.get("dry_run") else "DRY-RUN",
                "kind": act,
                "side": str(row.get("side") or "").upper(),
                "volume": _safe_float(row.get("volume"), 0.0),
                "price": _safe_float(row.get("open_price", row.get("sl", 0.0)), 0.0),
                "pnl_usd": None,
                "detail": f"ticket={row.get('ticket', '')} {row.get('reason', row.get('error', ''))}".strip(),
            })
        # A stopped worker's baskets are historical evidence, not live positions.
        # Preserve them separately; never fabricate an exit or rewrite the journal.
        if not paper_running:
            saved_paper_positions.extend(dict(p, snapshot_only=True, updated_utc=multi_raw.get("updated_utc")) for p in multi_open)
            multi_open = []
            for row in board[1:]:
                # The four champion symbols are the live demo account, not the
                # stopped paper worker: never stamp their row with the paper
                # snapshot state (that made BTC show "STOPPED · SAVED SNAPSHOT"
                # next to Mode=LIVE and +$91.18).
                if str(row.get("symbol")) in CHAMPION_SYMBOLS:
                    continue
                row["open_count"] = 0
                row["radar"] = {"status": "STOPPED · SAVED SNAPSHOT", "pct_to_trigger": 0}

        all_closed_trades: list[dict[str, Any]] = gold_trades + list(multi_trades)
        recent_for_feed: list[dict[str, Any]] = gold_trades[-30:] + list(multi_trades)[-60:]
        for tr in recent_for_feed:
            pnl = round(_safe_float(tr.get("net_pnl_usd", tr.get("pnl_usd", 0.0)), 0.0), 2)
            tr_sym = str(tr.get("symbol") or "XAUUSD_i")
            tr_venue = "STRATEGY SHADOW" if tr_sym == "XAUUSD_i" else "PAPER"
            feed.append({
                "ts_utc": _ledger_utc(tr),
                "chart_time": tr.get("closed_utc"),
                "symbol": tr_sym,
                "venue": tr_venue,
                "kind": "WIN" if pnl > 0 else "LOSS",
                "side": str(tr.get("side") or "").upper(),
                "volume": _safe_float(tr.get("total_volume", tr.get("lot", 0.0)), 0.0),
                "price": _safe_float(tr.get("exit_price", 0.0), 0.0),
                "pnl_usd": pnl,
                "detail": f"{tr.get('avg_entry', '')} -> {tr.get('exit_price', '')}",
            })
        feed.sort(key=lambda x: x.get("ts_utc", ""), reverse=True)

        shadow_n, shadow_net = today_by_sym.get("XAUUSD_i", (0, 0.0))
        gold_wm = normalize_gold_model((gold_raw or {}).get("wave_model"))
        return {
            "updated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "studio_build": self.studio_build,
            "gold": {
                "source": gold_source,
                "mode": gold_mode_label,
                "symbol": "XAUUSD_i",
                "login": gold_login,
                "server": gold_server,
                "risk_mult": gold_risk_mult,
                "wave_model": gold_wm,
                "wave_model_label": WAVE_MODEL_LABELS[gold_wm],
                "price": gold_display_price,
                "spread": round(max(0.0, gold_ask - gold_bid), 2),
                "balance_usd": gold_balance,
                "equity_usd": gold_equity,
                "pnl_usd": gold_pnl,
                "trades": gold_trades_cnt,
                "orders_filled": gold_orders_filled,
                "orders_rejected": int((gold_raw or {}).get("orders_rejected") or 0),
                "last_entry_event": (gold_raw or {}).get("last_entry_event") or {},
                "daily_guard": (gold_raw or {}).get("daily_guard") or {},
                "strategy_today": {"trades": shadow_n, "realized_usd": shadow_net, "day_utc": today_utc},
                "broker_today": {k: v for k, v in broker_day.items() if k != "rows"},
                "daily_loss_halted": gold_daily_halted,
                "open_count": len(gold_open),
                "snapshot_open_count": len(gold_saved_tickets),
                "saved_open_tickets": gold_saved_tickets,
                "updated_utc": gold_updated,
            },
            "multi": {
                "active": paper_running,
                "worker_session_id": paper_session if paper_running else None,
                "snapshot_only": multi_raw is not None and not paper_running,
                "preset": (multi_raw or {}).get("preset", "all"),
                "wave_model": normalize_wave_model((multi_raw or {}).get("wave_model")),
                "wave_model_label": WAVE_MODEL_LABELS[normalize_wave_model((multi_raw or {}).get("wave_model"))],
                "updated_utc": (multi_raw or {}).get("updated_utc"),
                "proven_pnl_usd": proven_pnl,
                "all_pnl_usd": all_non_gold_pnl,
                "trades": non_gold_trades,
                "open_count": len(multi_open),
            },
            "available_models": [
                {"id": m, "label": WAVE_MODEL_LABELS[m], "is_default": (m == DEFAULT_WAVE_MODEL)}
                for m in WAVE_MODEL_CHOICES
            ],
            "available_gold_models": [
                {"id": m, "label": WAVE_MODEL_LABELS[m], "is_default": (m == DEFAULT_GOLD_MODEL)}
                for m in GOLD_MODEL_CHOICES
            ],
            "summary": {
                # Total must reconcile Gold + every non-gold symbol.  The
                # proven-only figure remains available separately for the
                # NAS100/XAGUSD card; omitting the watchlist made the header
                # disagree with the board by the watchlist P&L.
                "combined_pnl_usd": round(gold_pnl + all_non_gold_pnl, 2),
                "proven_combined_pnl_usd": round(gold_pnl + proven_pnl, 2),
                "recording_active_symbols": recording_symbols_count,
                "total_symbols": len(ALL_STUDIO_SYMBOLS),
                "total_open_positions": len(gold_open) + len(multi_open) + len(champion_open_rows),
                "champion_open_positions": len(champion_open_rows),
                # Champion-only figures: the four live demo engines are the
                # account, the 21 paper symbols are a different strategy.
                "champion_symbols": list(CHAMPION_SYMBOLS),
                "champion_pnl_usd": round(sum(
                    float((_champ_board.get(s) or {}).get("pnl_usd") or 0.0)
                    for s in CHAMPION_SYMBOLS), 2),
                "champion_trades": sum(
                    int((_champ_board.get(s) or {}).get("trades") or 0)
                    for s in CHAMPION_SYMBOLS),
            },
            # The broker is the authority on what is still open: the engines'
            # own reports are empty for a ticket they adopted after a restart,
            # so the panel said "no confirmed open trade" while BTC 414621883
            # was open for 20 h (2026-12-15).
            "open_positions": gold_open + multi_open + champion_open_rows,
            "champion_open_positions": champion_open_rows,
            # Why the champion is quiet: the last tick each engine received, the
            # EA's terminal_connected flag and the engine's own last-bar decision.
            "champion_feed": _champion_feed_summary(self.root),
            "saved_paper_positions": saved_paper_positions,
            "paper_close_requests": self.paper_closes.read(),
            **({"_strategy_rows": all_closed_trades, "_broker_rows": broker_day.get("rows", []),
                "_shadow_positions": sh.get("open_positions", []) if not gold_stopped else []} if _for_curve else {}),
            "symbols_board": board,
            # "Last 5 Hours" must mean the last five hours from now, not the
            # last five hours ending at a stale trade in an old journal.
            "time_buckets": _compute_time_buckets(_ct_buckets, ref_ts=now_ts),
            "activity_feed": feed[:50],
            "supervisor": supervisor.status() if supervisor is not None else {"read_only": True, "workers": {}},
            "autostart": (getattr(supervisor, "autostart", {}) if supervisor is not None else {}),
        }

    def _collect_trade_pairs(self, sym: str, t_min: float, t_max: float) -> list[dict[str, Any]]:
        """Per-wave round-trips (open->close) from the paper-suite trade logs.

        One entry per completed wave: entry ts/price, exit ts/price, side, net
        P&L, engine, hold time, exit reason — which is exactly what the candle
        chart needs to draw a line for every trade from start to close.
        """
        pairs: list[dict[str, Any]] = []
        if sym in CHAMPION_SYMBOLS:
            # Champion round-trips come from the engines' own log + MT5, not
            # from the V5 paper journals (the account that is trading is the
            # demo account).
            from trade_mcp import broker_clock as _bc
            from trade_mcp import champion_ledger as _cl
            try:
                _files_dir = _bc.resolve_files_dir(self.root) or ""
                champ = _cl.champion_trades(self.root, sym, use_mt5=True, files_dir=_files_dir)
            except Exception:                                    # noqa: BLE001
                champ = {"trades": []}
            for tr in champ.get("trades") or []:
                o = _safe_float(tr.get("open_ts"), 0.0)
                c = _safe_float(tr.get("close_ts"), 0.0)
                if o <= 0.0 or c <= 0.0 or c < t_min or o > t_max:
                    continue
                pairs.append({
                    "open_ts": o,
                    "close_ts": c,
                    "open_price": round(_safe_float(tr.get("entry")), 5),
                    "close_price": round(_safe_float(tr.get("exit")), 5),
                    "side": str(tr.get("side") or "").upper(),
                    "pnl_usd": round(_safe_float(tr.get("pnl_usd"), 0.0), 2),
                    "engine": "champion",
                    "wave_id": tr.get("ticket"),
                    "reason": str(tr.get("status") or ""),
                    "volume": _safe_float(tr.get("volume"), 0.0),
                    "hold_sec": round(max(0.0, c - o), 1),
                    "ticket": tr.get("ticket"),
                })
            pairs.sort(key=lambda p: p["open_ts"])
            return pairs
        sources: list[tuple[Path, str | None]] = []
        if sym.upper() == "XAUUSD_I":
            sources.append((self.logs_dir / "gold_demo_v5_trades.jsonl", None))
        sources.append((self.logs_dir / "multi_symbol_aw_v5_trades.jsonl", sym.upper()))
        for path, want_symbol in sources:
            for tr in _tail_jsonl(path, max_lines=400):
                if want_symbol is not None and str(tr.get("symbol") or "").upper() != want_symbol:
                    continue
                open_ts = _parse_iso_ts(tr.get("opened_utc"))
                if open_ts is None:
                    open_ts = _safe_float(tr.get("opened_at"), 0.0) or None
                close_ts = _parse_iso_ts(tr.get("closed_utc"))
                if close_ts is None:
                    close_ts = _safe_float(tr.get("closed_at"), 0.0) or None
                open_px = _safe_float(tr.get("avg_entry") or tr.get("leg1_entry"), 0.0)
                close_px = _safe_float(tr.get("exit_price"), 0.0)
                if open_ts is None or close_ts is None or open_px <= 0.0 or close_px <= 0.0:
                    continue
                if close_ts < t_min or open_ts > t_max:
                    continue
                pairs.append({
                    "open_ts": float(open_ts),
                    "close_ts": float(close_ts),
                    "open_price": round(open_px, 5),
                    "close_price": round(close_px, 5),
                    "side": str(tr.get("side") or "").upper(),
                    "pnl_usd": round(_safe_float(tr.get("net_pnl_usd"), 0.0), 2),
                    "engine": str(tr.get("engine") or tr.get("regime") or ""),
                    "wave_id": tr.get("wave_id"),
                    "reason": str(tr.get("exit_reason") or ""),
                    "volume": _safe_float(tr.get("total_volume"), 0.0),
                    "hold_sec": _safe_float(tr.get("hold_seconds"), 0.0),
                })
        pairs.sort(key=lambda p: p["open_ts"])
        return pairs

    def _collect_markers(self, sym: str, t_min: float, t_max: float) -> list[dict[str, Any]]:
        markers: list[dict[str, Any]] = []
        if sym in CHAMPION_SYMBOLS:
            # Champion entry/exit dots from the engines' own log + MT5, never
            # from the paper journals.
            from trade_mcp import broker_clock as _bc
            from trade_mcp import champion_ledger as _cl
            try:
                champ = _cl.champion_trades(self.root, sym, use_mt5=True,
                                            files_dir=_bc.resolve_files_dir(self.root) or "")
            except Exception:                                    # noqa: BLE001
                champ = {"trades": []}
            for tr in champ.get("trades") or []:
                o = _safe_float(tr.get("open_ts"), 0.0)
                c = _safe_float(tr.get("close_ts"), 0.0)
                px_o = _safe_float(tr.get("entry"), 0.0)
                px_c = _safe_float(tr.get("exit"), 0.0)
                side = str(tr.get("side") or "").upper()
                if o > 0.0 and px_o > 0.0 and t_min <= o <= t_max:
                    markers.append({"ts": o, "price": px_o, "side": side, "pnl_usd": 1.0})
                if c > 0.0 and px_c > 0.0 and t_min <= c <= t_max:
                    markers.append({"ts": c, "price": px_c, "side": side,
                                    "pnl_usd": round(_safe_float(tr.get("pnl_usd"), 0.0), 2)})
            return markers
        if sym.upper() == "XAUUSD_I":
            demo_orders = _tail_jsonl(self.logs_dir / "gold_demo_v5_orders.jsonl", max_lines=200)
            for row in demo_orders:
                act = str(row.get("action") or "")
                if "OPEN" not in act and "CLOSE" not in act:
                    continue
                ots = _parse_iso_ts(row.get("engine_ts") or (row.get("opened_ts") if "OPEN" in act else None))
                px = _safe_float(row.get("open_price", row.get("price", 0.0)), 0.0)
                if ots is not None and px > 0.0 and t_min <= ots <= t_max:
                    markers.append({
                        "ts": ots,
                        "price": px,
                        "side": str(row.get("side") or "").upper(),
                        "pnl_usd": 1.0 if "OPEN" in act else 0.0,
                    })
            gold_tr = _tail_jsonl(self.logs_dir / "gold_demo_v5_trades.jsonl", max_lines=200)
            for tr in gold_tr:
                cts = _parse_iso_ts(tr.get("closed_at") or tr.get("closed_utc"))
                px = _safe_float(tr.get("exit_price"), 0.0)
                if cts is not None and px > 0.0 and t_min <= cts <= t_max:
                    markers.append({
                        "ts": cts,
                        "price": px,
                        "side": str(tr.get("side") or "").upper(),
                        "pnl_usd": round(_safe_float(tr.get("net_pnl_usd"), 0.0), 2),
                    })
        multi_tr = _tail_jsonl(self.logs_dir / "multi_symbol_aw_v5_trades.jsonl", max_lines=300)
        for tr in multi_tr:
            if str(tr.get("symbol") or "").upper() != sym.upper():
                continue
            cts = _parse_iso_ts(tr.get("closed_at") or tr.get("closed_utc"))
            px = _safe_float(tr.get("exit_price"), 0.0)
            if cts is not None and px > 0.0 and t_min <= cts <= t_max:
                markers.append({
                    "ts": cts,
                    "price": px,
                    "side": str(tr.get("side") or "").upper(),
                    "pnl_usd": round(_safe_float(tr.get("net_pnl_usd"), 0.0), 2),
                })
        return markers

    def _update_file_m1_candles(self, path: Path) -> dict[int, list[float]]:
        """Incrementally parse newly appended tick lines into M1 OHLC buckets (O(delta))."""
        key = str(path)
        try:
            size = path.stat().st_size
        except OSError:
            return {}
        with self._m1_lock:
            entry = self._m1_cache.get(key)
            if entry is None or size < int(entry["offset"]):
                entry = {"offset": 0, "m1": {}, "invalid_rows": 0}
                self._m1_cache[key] = entry
            if size == int(entry["offset"]):
                return dict(entry["m1"])
            offset = int(entry["offset"])
            m1_map: dict[int, list[float]] = entry["m1"]
            try:
                with path.open("rb") as fh:
                    fh.seek(offset)
                    while True:
                        pos_before = fh.tell()
                        raw_line = fh.readline()
                        if not raw_line:
                            break
                        if not raw_line.endswith(b"\n"):
                            fh.seek(pos_before)
                            break
                        s = raw_line.strip()
                        if not s:
                            continue
                        try:
                            row = json.loads(s.decode("utf-8"))
                        except (json.JSONDecodeError, UnicodeError):
                            entry["invalid_rows"] = int(entry.get("invalid_rows", 0)) + 1
                            continue
                        if not isinstance(row, dict):
                            continue
                        b = _safe_float(row.get("bid"), 0.0)
                        a = _safe_float(row.get("ask"), 0.0)
                        ts = _safe_float(row.get("ts"), 0.0)
                        if b <= 0.0 or a < b or ts <= 0.0:
                            continue
                        entry["clock_pair"] = (ts, _safe_float(row.get("received_ts_utc")))
                        px = 0.5 * (b + a)
                        bucket = (int(ts) // 60) * 60
                        cur = m1_map.get(bucket)
                        if cur is None:
                            m1_map[bucket] = [px, px, px, px, 1.0]
                        else:
                            if px > cur[1]:
                                cur[1] = px
                            if px < cur[2]:
                                cur[2] = px
                            cur[3] = px
                            cur[4] += 1.0
                    entry["offset"] = fh.tell()
            except OSError:
                pass
            # Bound cache entries to avoid unbounded memory growth over weeks
            if len(self._m1_cache) > 96:
                oldest_k = next(iter(self._m1_cache))
                if oldest_k != key:
                    self._m1_cache.pop(oldest_k, None)
            return dict(m1_map)

    def build_candles(self, symbol: str, *, tf: str = "M5", limit: int = 600) -> dict[str, Any]:
        """Build OHLC candlestick bars (M1, M5, M15, M30, H1, H4) from recorded tick logs."""
        sym = symbol.strip() or "XAUUSD_i"
        tf_key = str(tf or "M5").strip().upper()
        if tf_key not in CANDLE_TIMEFRAMES:
            tf_key = "M5"
        tf_sec = CANDLE_TIMEFRAMES[tf_key]
        lim = max(20, min(1500, int(limit)))

        files = _all_tick_files(self.logs_dir, sym, max_files=14)
        merged_m1: dict[int, list[float]] = {}
        invalid_rows = 0
        chart_now = None
        for p in files:
            part = self._update_file_m1_candles(p)
            with self._m1_lock:
                entry = self._m1_cache.get(str(p), {})
                invalid_rows += int(entry.get("invalid_rows", 0))
                stamp, received = entry.get("clock_pair", (0, 0))
                age = time.time() - received
                if received and 0 <= age <= 60:
                    chart_now = stamp + age
            for b_ts, vals in part.items():
                cur = merged_m1.get(b_ts)
                if cur is None:
                    merged_m1[b_ts] = list(vals)
                else:
                    if vals[1] > cur[1]:
                        cur[1] = vals[1]
                    if vals[2] < cur[2]:
                        cur[2] = vals[2]
                    cur[3] = vals[3]
                    cur[4] += vals[4]

        # 1) Start with MT5 broker historical candles (prior hours/days even when local recorder was off)
        mt5_agg = self._fetch_mt5_candles(sym, tf_key, lim)
        agg: dict[int, list[float]] = {tb: list(vals) for tb, vals in mt5_agg.items()}

        # 2) Overlay local recorded tick-log bars (fills missing buckets and live-updates newest candle)
        local_agg: dict[int, list[float]] = {}
        for m1_ts in sorted(merged_m1.keys()):
            op, hi, lo, cl, cnt = merged_m1[m1_ts]
            tb = (m1_ts // tf_sec) * tf_sec
            cur = local_agg.get(tb)
            if cur is None:
                local_agg[tb] = [op, hi, lo, cl, cnt]
            else:
                if hi > cur[1]:
                    cur[1] = hi
                if lo < cur[2]:
                    cur[2] = lo
                cur[3] = cl
                cur[4] += cnt

        newest_local_tb = max(local_agg.keys()) if local_agg else -1
        for tb, vals in local_agg.items():
            cur = agg.get(tb)
            if cur is None:
                agg[tb] = list(vals)
            elif tb == newest_local_tb:
                # Merge live ticks into the active rightmost candle without overwriting MT5 open
                cur[1] = max(cur[1], vals[1])
                cur[2] = min(cur[2], vals[2])
                cur[3] = vals[3]
                cur[4] = max(cur[4], vals[4])

        keys = sorted(agg.keys())[-lim:]
        multi_day = bool(keys and (keys[-1] - keys[0]) >= 64800)
        fmt = "%m-%d %H:%M" if (tf_sec >= 3600 or multi_day) else "%H:%M"
        candles: list[dict[str, Any]] = []
        for tb in keys:
            op, hi, lo, cl, cnt = agg[tb]
            candles.append({
                "t": tb,
                "time": datetime.fromtimestamp(tb, tz=timezone.utc).strftime(fmt),
                "o": round(op, 5),
                "h": round(hi, 5),
                "l": round(lo, 5),
                "c": round(cl, 5),
                "ticks": int(cnt),
            })

        markers: list[dict[str, Any]] = []
        if candles:
            markers = self._collect_markers(sym, float(candles[0]["t"]), float(candles[-1]["t"] + tf_sec))
        pairs: list[dict[str, Any]] = []
        if keys:
            pairs = self._collect_trade_pairs(sym, float(keys[0]), float(keys[-1] + tf_sec))

        src_label = (
            "MT5 + LIVE TICKS" if (mt5_agg and local_agg)
            else ("MT5 HISTORY" if mt5_agg else "TICK LOG")
        )
        return {
            "symbol": sym,
            "tf": tf_key,
            "tf_sec": tf_sec,
            "time_basis": CHART_TIME,
            "chart_now_ts": chart_now,
            "source": src_label,
            "files_count": len(files),
            "invalid_rows": invalid_rows,
            "file": files[-1].name if files else None,
            "count": len(candles),
            "candles": candles,
            "markers": markers,
            "pairs": pairs,
        }

    def build_ticks(self, symbol: str, *, max_points: int = 900) -> dict[str, Any]:
        """Return second-by-second live tick series + spread + markers for any symbol."""
        sym = symbol.strip() or "XAUUSD_i"
        lim = max(30, min(1800, int(max_points)))
        p = _latest_tick_file(self.logs_dir, sym)
        raw_pts: list[dict[str, Any]] = []
        if p is not None:
            rows = _tail_jsonl(p, max_lines=4500, max_bytes=786_432)
            for r in rows:
                b = _safe_float(r.get("bid"), 0.0)
                a = _safe_float(r.get("ask"), 0.0)
                ts = _safe_float(r.get("ts"), 0.0)
                if b > 0.0 and a >= b and ts > 0.0:
                    raw_pts.append({
                        "ts": ts,
                        "sec": int(ts),
                        "bid": round(b, 5),
                        "ask": round(a, 5),
                        "price": round(0.5 * (b + a), 5),
                    })

        # Keep true 1-second resolution (latest quote in each second); preserve raw ticks if < 20 distinct seconds
        by_sec: dict[int, dict[str, Any]] = {}
        for pt in raw_pts:
            by_sec[pt["sec"]] = pt
        if len(by_sec) >= 20:
            ordered = [by_sec[k] for k in sorted(by_sec.keys())[-lim:]]
        else:
            ordered = raw_pts[-lim:]

        points: list[dict[str, Any]] = [
            {
                "ts": pt["ts"],
                "time": datetime.fromtimestamp(pt["ts"], tz=timezone.utc).strftime("%H:%M:%S"),
                "bid": pt["bid"],
                "ask": pt["ask"],
                "price": pt["price"],
            }
            for pt in ordered
        ]

        markers: list[dict[str, Any]] = []
        if points:
            markers = self._collect_markers(sym, float(points[0]["ts"]), float(points[-1]["ts"]))

        last_bid = points[-1]["bid"] if points else 0.0
        last_ask = points[-1]["ask"] if points else 0.0
        return {
            "symbol": sym,
            "file": p.name if p is not None else None,
            "count": len(points),
            "last_bid": last_bid,
            "last_ask": last_ask,
            "spread": round(max(0.0, last_ask - last_bid), 5),
            "points": points,
            "time_basis": CHART_TIME,
            "markers": markers,
        }


    def build_whatif(self, symbol: str, *, side: str, entry_ts: float, entry_price: float,
                     close_ts: float, volume: float, banked_pnl: float) -> dict[str, Any]:
        """Counterfactual for a CLOSED trade: if it had stayed open from entry until now.

        Read-only incremental scan of the 1-second tick archive using bid exits for BUY, ask for SELL. Reports the
        favorable extreme (points and, for XAUUSD, USD at 100 oz/lot) and the P&L now,
        next to the actually-banked P&L — i.e. what was left on the table by closing.
        """
        sym = symbol.strip() or "XAUUSD_i"
        side_u = (side or "BUY").strip().upper()
        live = float(close_ts or 0.0) <= 0.0
        if side_u not in ("BUY", "SELL"):
            return {"ok": False, "error": "side must be BUY or SELL"}
        try:
            entry_price = float(entry_price)
        except (TypeError, ValueError):
            return {"ok": False, "error": "entry_price must be a number"}
        if entry_price <= 0.0:
            return {"ok": False, "error": "entry_price must be > 0"}
        entry_ts = float(entry_ts or 0.0)
        close_ts = float(close_ts or 0.0)
        volume = max(0.0, float(volume or 0.0))
        banked = float(banked_pnl or 0.0)
        files = _all_tick_files(self.logs_dir, sym, max_files=(2 if live else 30))
        is_gold = sym.upper().startswith("XAUUSD")
        mult = 100.0 if is_gold else 1.0
        ticks = self._excursions.read(files, entry_ts, side_u == "BUY")
        if not ticks.peak or not ticks.last:
            return {"ok": True, "symbol": sym, "side": side_u, "n_ticks": 0, "banked_pnl": round(banked, 2),
                    "note": "No recorded ticks since entry — nothing to compare."}
        peak_px, peak_ts = ticks.peak
        last_px, last_ts = ticks.last
        fav_peak = (peak_px - entry_price) if side_u == "BUY" else (entry_price - peak_px)
        fav_now = (last_px - entry_price) if side_u == "BUY" else (entry_price - last_px)
        pnl_peak = fav_peak * volume * mult
        pnl_now = fav_now * volume * mult
        delta_pts = round(fav_peak - fav_now, 6)
        out = {
            "ok": True,
            "symbol": sym,
            "side": side_u,
            "mode": "live" if live else "closed",
            "n_ticks": ticks.count,
            "entry_price": round(entry_price, 6),
            "peak_price": round(peak_px, 6),
            "peak_ts": peak_ts,
            "last_price": round(last_px, 6),
            "last_ts": last_ts,
            "volume": volume,
            "moves_points": {"to_peak": round(fav_peak, 6), "to_now": round(fav_now, 6)},
            "pnl_usd": ({"to_peak": round(pnl_peak, 2), "to_now": round(pnl_now, 2)} if is_gold else None),
            "banked_pnl": (0.0 if live else round(banked, 2)),
            "delta_peak_usd": ((round(pnl_peak - pnl_now, 2) if live else round(pnl_peak - banked, 2)) if is_gold else None),
            "delta_peak_points": delta_pts,
            "contract_note": "Bid/ask exit estimate, before fees or slippage. USD uses 100 oz/lot for Gold; other symbols in points.",
        }
        return out

    def build_offline_ticks(self, symbol: str, *, start_ts: float, end_ts: float, max_points: int = 1500) -> dict[str, Any]:
        """Read-only replay of the recorded 1-second tick archive for any symbol.

        Streams logs/s1_ticks_<SYM>_*.jsonl, keeps only rows with
        start_ts <= ts < end_ts, buckets to whole seconds, then stride-samples to
        at most max_points. Also reports archive-quality stats (coverage, max gap,
        gaps > 60s, max frozen run, worst spread) so you can see exactly when the
        recorder stopped or the feed froze. No MT5, no orders, no journal writes.
        """
        sym = symbol.strip() or "XAUUSD_i"
        lim = max(60, min(6000, int(max_points)))
        t0, t1 = float(start_ts), float(end_ts)
        if not (_math_isfinite(t0) and _math_isfinite(t1) and t1 > t0):
            return {"ok": False, "error": "invalid range: need start < end (epoch seconds)", "symbol": sym}
        if (t1 - t0) > 4 * 86400.0:
            return {"ok": False, "error": "range too large (max 96h)", "symbol": sym}
        files = _all_tick_files(self.logs_dir, sym)

        # Pass 1: aggregate stats over the window (cheap scan, no point storage)
        rows_in_win = 0
        first_ts = None
        last_ts = None
        prev_ts = None
        max_gap = 0.0
        max_gap_at = None
        gap_count = 0
        frozen_run = 0
        frozen_max = 0
        prev_q = None
        spr_max = 0.0
        spr_sum = 0.0
        bad_rows = 0
        by_sec: dict[int, tuple[float, float, float]] = {}
        for p in files:
            try:
                fh = p.open("r", encoding="utf-8", errors="ignore")
            except OSError:
                continue
            with fh:
                for line in fh:
                    s = line.strip()
                    if not s:
                        continue
                    try:
                        r = json.loads(s)
                        ts = float(r["ts"]); b = float(r["bid"]); a = float(r["ask"])
                    except Exception:
                        bad_rows += 1
                        continue
                    if not (t0 <= ts < t1):
                        continue
                    if not (_math_isfinite(ts) and _math_isfinite(b) and _math_isfinite(a)) or b <= 0.0 or a < b:
                        bad_rows += 1
                        continue
                    rows_in_win += 1
                    if first_ts is None or ts < first_ts:
                        first_ts = ts
                    if last_ts is None or ts > last_ts:
                        last_ts = ts
                    if prev_ts is not None:
                        gap = ts - prev_ts
                        if gap > max_gap:
                            max_gap = gap
                            max_gap_at = ts
                        if gap > 60.0:
                            gap_count += 1
                    # Frozen runs are counted on raw tick equality (same bid&ask)
                    if prev_q == (b, a):
                        frozen_run += 1
                        if frozen_run > frozen_max:
                            frozen_max = frozen_run
                    else:
                        frozen_run = 1
                        prev_q = (b, a)
                    prev_ts = ts
                    if last_ts is not None:
                        spr = (a - b)
                        mid = 0.5 * (a + b)
                        if mid > 0.0:
                            sp = spr / mid * 100.0
                            if sp > spr_max:
                                spr_max = sp
                        spr_sum += spr
                    by_sec[int(ts)] = (ts, b, a)

        # Stride-sample the per-second buckets to at most lim points
        secs = sorted(by_sec.keys())
        if len(secs) > lim:
            step = len(secs) / lim
            picked = [secs[int(i * step)] for i in range(lim)]
            secs = sorted(set(picked))
        points: list[dict[str, Any]] = []
        for sec in secs:
            ts, b, a = by_sec[sec]
            points.append({
                "ts": ts,
                "time": datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%H:%M:%S"),
                "bid": round(b, 5),
                "ask": round(a, 5),
                "price": round(0.5 * (b + a), 5),
            })

        mid_spr_pct = 0.0
        if rows_in_win:
            total_mid = 0.0
            # avg spread % over sampled points is enough for display
            cnt = 0
            for pt in points:
                m = 0.5 * (pt["bid"] + pt["ask"])
                if m > 0:
                    total_mid += (pt["ask"] - pt["bid"]) / m * 100.0
                    cnt += 1
            mid_spr_pct = (total_mid / cnt) if cnt else 0.0

        return {
            "ok": True,
            "symbol": sym,
            "time_basis": CHART_TIME,
            "start": t0,
            "end": t1,
            "count": rows_in_win,
            "points": points,
            "files": [p.name for p in files],
            "files_count": len(files),
            "first_ts": first_ts,
            "last_ts": last_ts,
            "max_gap_sec": round(max_gap, 1),
            "max_gap_at": (datetime.fromtimestamp(max_gap_at, tz=timezone.utc).strftime("%H:%M:%S") if max_gap_at else None),
            "gaps_over_60s": gap_count,
            "frozen_max_run": frozen_max,
            "spread_avg_pct": round(mid_spr_pct, 4),
            "spread_max_pct": round(spr_max, 4),
            "bad_rows": bad_rows,
        }

    def build_trade_report(self, symbol: str, open_ts: float, close_ts: float | None = None) -> dict[str, Any]:
        """Forensic 1-second tick report for ONE closed trade (chart click).

        Finds the journal row, then scans the recorded 1s tick files for the
        holding window (plus 60s lead-in and 20s trail-out) and prints a
        plain-text report: raw journal row verbatim, excursion statistics
        (MFE/MAE with timestamps), and every per-second quote. Designed to be
        copied from the Studio "Trade Report" tab straight into a chat.
        """
        sym = (symbol or "XAUUSD_i").strip() or "XAUUSD_i"
        try:
            t_open = float(open_ts)
        except Exception:
            t_open = 0.0
        if not _math_isfinite(t_open) or t_open <= 0.0:
            return {"ok": False, "error": "open_ts must be epoch seconds"}
        t_close: float | None = None
        if close_ts is not None:
            try:
                c = float(close_ts)
                if _math_isfinite(c) and c > 0.0:
                    t_close = c
            except Exception:
                t_close = None

        # ---- locate the trade row ---------------------------------------------
        # Champion symbols have no paper journal: their Entry -> Exit lives in
        # the engine's own trader.log (net after costs) + MT5 deal history.
        row: dict[str, Any] | None = None
        if sym in CHAMPION_SYMBOLS:
            from trade_mcp import broker_clock as _bc
            from trade_mcp import champion_ledger as _cl
            try:
                champ = _cl.champion_trades(self.root, sym, use_mt5=True,
                                            files_dir=_bc.resolve_files_dir(self.root) or "")
            except Exception:                                    # noqa: BLE001
                champ = {"trades": []}
            best_row = None
            best_dist = float("inf")
            for tr in champ.get("trades") or []:
                o = _safe_float(tr.get("open_ts"), 0.0)
                if o <= 0.0:
                    continue
                d = abs(o - t_open)
                if d < best_dist:
                    best_dist, best_row = d, tr
            if best_row is None or best_dist > 5.0:
                return {"ok": False,
                        "error": f"no champion trade found for {sym} with open_ts within 5s of {t_open}"}
            _o = _safe_float(best_row.get("open_ts"), t_open)
            _c = _safe_float(best_row.get("close_ts"), 0.0) or (t_close or t_open)
            row = {
                "symbol": sym, "ticket": best_row.get("ticket"), "side": best_row.get("side"),
                "volume": best_row.get("volume"), "avg_entry": best_row.get("entry"),
                "exit_price": best_row.get("exit"), "net_pnl_usd": best_row.get("pnl_usd"),
                "opened_utc": datetime.fromtimestamp(_o, tz=timezone.utc).isoformat(),
                "closed_utc": datetime.fromtimestamp(_c, tz=timezone.utc).isoformat(),
                "engine": "champion", "regime": "champion", "wave_id": best_row.get("ticket"),
                "exit_reason": best_row.get("status"), "total_volume": best_row.get("volume"),
                "hold_seconds": round(max(0.0, _c - _o), 1),
            }
        else:
            sources: list[tuple[Path, str | None]] = []
            if sym.upper() == "XAUUSD_I":
                sources.append((self.logs_dir / "gold_demo_v5_trades.jsonl", None))
            sources.append((self.logs_dir / "multi_symbol_aw_v5_trades.jsonl", sym.upper()))
            best_row: dict[str, Any] | None = None
            best_dist = float("inf")
            for path, want_symbol in sources:
                for tr in _tail_jsonl(path, max_lines=4000, max_bytes=8 * 1024 * 1024):
                    if not isinstance(tr, dict):
                        continue
                    if want_symbol is not None and str(tr.get("symbol") or "").upper() != want_symbol:
                        continue
                    o_ts = _parse_iso_ts(tr.get("opened_utc"))
                    if o_ts is None:
                        o_ts = _safe_float(tr.get("opened_at"), 0.0) or None
                    if o_ts is None:
                        continue
                    d = abs(o_ts - t_open)
                    if d < best_dist:
                        best_dist = d
                        best_row = tr
            if best_row is None or best_dist > 5.0:
                return {
                    "ok": False,
                    "error": f"no journal row found for symbol {sym} with opened_utc within 5s of {t_open}",
                    "nearest_open_ts": (_parse_iso_ts(best_row.get("opened_utc")) if best_row else None),
                }
            row = best_row
        row_open = _parse_iso_ts(row.get("opened_utc")) or _safe_float(row.get("opened_at"), t_open) or t_open
        row_close = _parse_iso_ts(row.get("closed_utc")) or _safe_float(row.get("closed_at"), 0.0) or t_close
        if t_close is None:
            t_close = row_close
        if t_close is None or t_close <= row_open:
            return {"ok": False, "error": "could not resolve close time for this trade"}

        side = str(row.get("side") or "").upper() or "?"
        entry = _safe_float(row.get("avg_entry") or row.get("leg1_entry"), 0.0)
        exit_px = _safe_float(row.get("exit_price"), 0.0)
        pnl = _safe_float(row.get("net_pnl_usd"), 0.0)
        vol = _safe_float(row.get("total_volume"), 0.0)
        eng = str(row.get("engine") or row.get("regime") or "")
        reason = str(row.get("exit_reason") or "")
        wave = row.get("wave_id")
        hold = _safe_float(row.get("hold_seconds"), 0.0) or (t_close - row_open)
        is_buy = side == "BUY"

        # ---- scan recorded 1s ticks for the forensic window -------------------
        t0, t1 = row_open - 60.0, t_close + 20.0
        files = _all_tick_files(self.logs_dir, sym)
        by_sec: dict[int, dict[str, float]] = {}
        rows_in_win = 0
        bad_rows = 0
        for p in files:
            try:
                fh = p.open("r", encoding="utf-8", errors="ignore")
            except OSError:
                continue
            with fh:
                for line in fh:
                    s = line.strip()
                    if not s:
                        continue
                    try:
                        r = json.loads(s)
                        ts = float(r["ts"]); b = float(r["bid"]); a = float(r["ask"])
                    except Exception:
                        bad_rows += 1
                        continue
                    if not (t0 <= ts < t1):
                        continue
                    if not (_math_isfinite(ts) and _math_isfinite(b) and _math_isfinite(a)) or b <= 0.0 or a < b:
                        bad_rows += 1
                        continue
                    rows_in_win += 1
                    sec = int(ts)
                    bk = by_sec.get(sec)
                    if bk is None:
                        by_sec[sec] = {
                            "first_bid": b, "last_bid": b, "last_ask": a,
                            "min_bid": b, "max_bid": b, "min_ask": a, "max_ask": a,
                            "n": 1.0,
                        }
                    else:
                        bk["last_bid"] = b
                        bk["last_ask"] = a
                        if b < bk["min_bid"]:
                            bk["min_bid"] = b
                        if b > bk["max_bid"]:
                            bk["max_bid"] = b
                        if a < bk["min_ask"]:
                            bk["min_ask"] = a
                        if a > bk["max_ask"]:
                            bk["max_ask"] = a
                        bk["n"] += 1.0

        secs = sorted(by_sec.keys())

        # ---- excursions over the holding window (entry -> exit) ----------------
        def _signed(px: float) -> float:
            return (px - entry) if is_buy else (entry - px)

        mfe_val = 0.0
        mfe_ts = None
        mae_val = 0.0
        mae_ts = None
        best_bid = None
        best_bid_ts = None
        worst_bid = None
        worst_bid_ts = None
        hold_secs = [sec for sec in secs if row_open <= sec < t_close]
        for sec in hold_secs:
            bk = by_sec[sec]
            fav_px = bk["max_bid"] if is_buy else bk["min_bid"]
            adv_px = bk["min_bid"] if is_buy else bk["max_bid"]
            fav = _signed(fav_px)
            adv = _signed(adv_px)  # negative when under water
            if fav > mfe_val:
                mfe_val, mfe_ts = fav, float(sec)
            if adv < mae_val:
                mae_val, mae_ts = adv, float(sec)
            if is_buy:
                if best_bid is None or bk["max_bid"] > best_bid:
                    best_bid, best_bid_ts = bk["max_bid"], float(sec)
                if worst_bid is None or bk["min_bid"] < worst_bid:
                    worst_bid, worst_bid_ts = bk["min_bid"], float(sec)
            else:
                if best_bid is None or bk["min_bid"] < best_bid:
                    best_bid, best_bid_ts = bk["min_bid"], float(sec)
                if worst_bid is None or bk["max_bid"] > worst_bid:
                    worst_bid, worst_bid_ts = bk["max_bid"], float(sec)

        def _bid_at(sec_target: int) -> float | None:
            if not secs:
                return None
            cand = [sec for sec in secs if sec <= sec_target]
            if cand:
                sec = cand[-1]
            else:
                sec = secs[0]
            return by_sec[sec]["last_bid"]

        q_marks: list[tuple[str, float | None]] = []
        for frac, lbl in ((0.25, "25%"), (0.50, "50%"), (0.75, "75%")):
            q_marks.append((lbl, _bid_at(int(row_open + frac * (t_close - row_open)))))

        left_on_table = None
        if best_bid is not None:
            left_on_table = (_signed(best_bid) - _signed(exit_px))  # how much favorite move was NOT banked

        # ---- render the text report -------------------------------------------
        def _utc(ts: float) -> str:
            return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

        def _hms(ts: float) -> str:
            return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%H:%M:%S")

        def _fmt(v: float | None, nd: int = 3) -> str:
            return "—" if v is None else f"{v:.{nd}f}"

        L: list[str] = []
        add = L.append
        add(f"TRADE REPORT — {sym}   generated {_utc(time.time())} UTC")
        add("=" * 74)
        add(f"ENGINE  {eng or '?'}   REGIME {row.get('regime') or '?'}   wave_id={wave}")
        _venue = "MT5 DEMO" if sym in CHAMPION_SYMBOLS else ('STRATEGY SHADOW' if sym == 'XAUUSD_i' else 'PAPER')
        add(f"SIDE    {side}   VOLUME {vol}   VENUE {_venue}")
        add(f"MT5 CHART CLOCK · OPENED  {_utc(row_open)}   CLOSED  {_utc(t_close)}   HOLD {hold:.0f}s")
        if exit_px > 0.0:
            add(f"ENTRY   {_fmt(entry)}   EXIT {_fmt(exit_px)}   DELTA {exit_px - entry:+.3f} ({'adverse' if (_signed(exit_px) < 0) else 'favorable'} for your side)")
        else:
            # The engine log records the net but not the exit price; without an
            # MT5 exit deal there is no honest number to print here.
            add(f"ENTRY   {_fmt(entry)}   EXIT — (not in engine log; MT5 exit deal not found)")
        add(f"NET P&L {pnl:+.2f} USD   REASON {reason or '?'}")
        add("")
        add("RAW CHAMPION ROW (engine log + MT5):" if sym in CHAMPION_SYMBOLS
            else "RAW JOURNAL ROW (verbatim):")
        add(json.dumps(row, ensure_ascii=False, sort_keys=True))
        add("-" * 74)
        add(f"WINDOW  {_hms(t0)} -> {_hms(t1)}  (60s before entry + hold + 20s after exit)")
        add(f"TICKS   {rows_in_win} rows in window · {len(hold_secs)} holding seconds with data · bad_rows={bad_rows}")
        add(f"FILES   {len(files)} tick file(s) scanned: {', '.join(p.name for p in files[-3:])}")
        add("-" * 74)
        add("EXCURSIONS (hold window only)")
        add(f"MFE (best unrealized)    {mfe_val:+.3f} price @ {_hms(mfe_ts) if mfe_ts else '—'}   (+{(mfe_ts - row_open) if mfe_ts else 0:.0f}s after entry)")
        add(f"MAE (worst unrealized)   {mae_val:+.3f} price @ {_hms(mae_ts) if mae_ts else '—'}   (+{(mae_ts - row_open) if mae_ts else 0:.0f}s after entry)")
        add(f"Best  bid after entry    {_fmt(best_bid)} @ {_hms(best_bid_ts) if best_bid_ts else '—'}")
        add(f"Worst bid after entry    {_fmt(worst_bid)} @ {_hms(worst_bid_ts) if worst_bid_ts else '—'}")
        add("Price @ 25/50/75% of hold:  " + " / ".join(f"{lbl}={_fmt(px)}" for lbl, px in q_marks))
        if left_on_table is not None:
            add(f"Favorable move NOT banked (exit vs best): {left_on_table:+.3f} price")
        add("-" * 74)
        add("PER-SECOND QUOTES (MT5 chart clock)   spr=spread  d=bid-ENTRY  n=ticks in second")
        add(f"time       bid        ask        spr      dEntry     n")
        open_sec, close_sec = int(row_open), int(t_close)
        for sec in secs:
            bk = by_sec[sec]
            lb, la = bk["last_bid"], bk["last_ask"]
            spr = la - lb
            d_entry = lb - entry
            line = f"{_hms(sec)}  {lb:9.3f}  {la:9.3f}  {spr:7.3f}  {d_entry:+8.3f}  {int(bk['n']):4d}"
            if sec == open_sec:
                line = f">>> ENTRY {side} @ {_fmt(entry)}   " + line
            elif sec == close_sec:
                line = f">>> EXIT  {reason or ''} @ {_fmt(exit_px)}   " + line
            add(line)
        add("=" * 74)
        add("END OF REPORT")
        report = "\n".join(L)
        return {
            "ok": True,
            "symbol": sym,
            "open_ts": row_open,
            "close_ts": t_close,
            "wave_id": wave,
            "pnl_usd": pnl,
            "reason": reason,
            "ticks_in_window": rows_in_win,
            "seconds_with_data": len(secs),
            "mfe": round(mfe_val, 5),
            "mae": round(mae_val, 5),
            "report": report,
        }

    def build_offline_symbols(self) -> dict[str, Any]:
        """List champion symbols that have recorded tick archives + their day range.

        The archive is the champion's 1-second tape (the tab says so); listing
        the 21 paper symbols here only invited comparing a paper replay with
        the live demo account. Only the four champion symbols are offered.
        """
        rows: dict[str, dict[str, Any]] = {}
        try:
            for p in sorted(self.logs_dir.glob("s1_ticks_*.jsonl")):
                m = TICK_ARCHIVE_RE.match(p.name)
                if not m:
                    continue
                sym, day = m.group(1), m.group(2)
                if sym not in CHAMPION_SYMBOLS:
                    continue
                info = rows.setdefault(sym, {"symbol": sym, "files": 0, "bytes": 0, "days": []})
                info["files"] += 1
                try:
                    info["bytes"] += int(p.stat().st_size)
                except OSError:
                    pass
                info["days"].append(day)
        except OSError:
            pass
        items = []
        for sym in sorted(rows):
            info = rows[sym]
            days = sorted(set(info["days"]))
            tail = _tail_jsonl(self.logs_dir / f"s1_ticks_{sym}_{days[-1]}.jsonl", max_lines=5, max_bytes=8192)
            items.append({
                "symbol": sym,
                "files": info["files"],
                "bytes": info["bytes"],
                "last_chart_ts": tail[-1].get("ts") if tail else None,
                "first_day": days[0] if days else None,
                "last_day": days[-1] if days else None,
            })
        return {"ok": True, "symbols": items}

    def build_chart(self, symbol: str, *, max_points: int = 240) -> dict[str, Any]:
        """Backward-compatible live tick chart endpoint (delegates to build_ticks)."""
        return self.build_ticks(symbol, max_points=max_points)

    @staticmethod
    def _load_dedup_tick_segments(
        files: list[Path],
        *,
        gap_split_sec: float = 120.0,
        dedupe_sec: float = 0.22,
        freeze_split_sec: float = 300.0,
    ) -> list[list[tuple[float, float, float]]]:
        """Load deduplicated (`>=0.22s`), freeze-stripped tick segments matching `audit_and_fix_gold_bugs`."""
        raw_ticks: list[tuple[float, float, float]] = []
        for p in files:
            try:
                with p.open("rb") as fh:
                    for raw_line in fh:
                        s = raw_line.strip()
                        if not s:
                            continue
                        try:
                            row = json.loads(s.decode("utf-8"))
                        except (json.JSONDecodeError, UnicodeError):
                            continue
                        if not isinstance(row, dict):
                            continue
                        b = _safe_float(row.get("bid"), 0.0)
                        a = _safe_float(row.get("ask"), 0.0)
                        ts = _safe_float(row.get("ts"), 0.0)
                        if b > 0.0 and a >= b and ts > 0.0:
                            raw_ticks.append((ts, b, a))
            except OSError:
                continue
        if not raw_ticks:
            return []

        raw_ticks.sort(key=lambda r: r[0])

        # Deduplicate overlapping recorders (~0.30s cadence -> keep 1 tick per >= dedupe_sec)
        deduped: list[tuple[float, float, float]] = []
        last_kept_ts = -1e18
        for ts, bid, ask in raw_ticks:
            if (ts - last_kept_ts) >= dedupe_sec:
                deduped.append((ts, bid, ask))
                last_kept_ts = ts

        # Split at disconnects / overnight rollover gaps > gap_split_sec
        segs_raw: list[list[tuple[float, float, float]]] = []
        cur: list[tuple[float, float, float]] = []
        for row in deduped:
            if cur and (row[0] - cur[-1][0]) > gap_split_sec:
                segs_raw.append(cur)
                cur = [row]
            else:
                cur.append(row)
        if cur:
            segs_raw.append(cur)

        # Split across any >= freeze_split_sec identical-quote freeze and strip frozen trailing tails
        # (bit-for-bit identical to _trim_frozen_segment_tails on trailing Friday->Saturday freezes,
        # and also splits cleanly if a recorder ran continuously across an entire weekend).
        segs: list[list[tuple[float, float, float]]] = []
        for seg in segs_raw:
            n = len(seg)
            if n < 2:
                if seg:
                    segs.append(seg)
                continue
            seg_start = 0
            run_start = 0
            for i in range(1, n):
                if seg[i][1] != seg[run_start][1] or seg[i][2] != seg[run_start][2]:
                    if (seg[i - 1][0] - seg[run_start][0]) >= freeze_split_sec:
                        kept = seg[seg_start : run_start + 1]
                        if kept:
                            segs.append(kept)
                        seg_start = i
                    run_start = i
            if (seg[n - 1][0] - seg[run_start][0]) >= freeze_split_sec:
                kept = seg[seg_start : run_start + 1]
                if kept:
                    segs.append(kept)
            else:
                kept = seg[seg_start:]
                if kept:
                    segs.append(kept)
        return segs

    def _replay_symbol_v5(
        self,
        symbol: str,
        *,
        risk_mult: float = 1.0,
        wave_model: str = DEFAULT_WAVE_MODEL,
    ) -> dict[str, Any]:
        """Run cached V5 Paper Replay (`COMBO_AW_V5_24H`) on ALL recorded real ticks for one symbol."""
        base_sym = "XAUUSD_i" if symbol.upper() in ("XAUUSD_I", "XAUUSD_I_PAPER") else symbol
        rm = max(0.5, min(3.0, float(risk_mult)))
        rm_key = f"{rm:.2g}"
        wm = normalize_wave_model(wave_model)
        files = _all_tick_files(self.logs_dir, base_sym, max_files=0)
        sig = tuple((p.name, p.stat().st_size) for p in files if p.is_file())
        cache_key = (base_sym.upper(), rm_key, wm)
        now = time.time()

        with self._replay_lock:
            cached = self._replay_cache.get(cache_key)
            if cached is not None and (cached["sig"] == sig or (now - float(cached["ts"])) < 180.0):
                return cached

        if not files:
            empty = {"sig": sig, "ts": now, "trades": [], "ticks": 0, "files": 0}
            with self._replay_lock:
                self._replay_cache[cache_key] = empty
            return empty

        from trade_mcp.all_weather_paper import AllWeatherPaperSuite
        from trade_mcp.multi_symbol_aw_v4 import (
            GOLD_REF_SL_RISK_USD,
            GOLD_REF_SPREAD,
            AlpariSymbolSpec,
            NormalizedAllWeatherV5,
            analyze_scale_free_m1_context,
            compute_risk_parity_lot_scale,
            load_alpari_specs,
        )
        from trade_mcp.s1_velocity_surfer import _mini_m1_context, analyze_m1_sr_context

        segs = self._load_dedup_tick_segments(
            files,
            gap_split_sec=120.0,
            dedupe_sec=0.22,
            freeze_split_sec=300.0,
        )
        total_ticks = sum(len(s) for s in segs)
        if total_ticks < 60:
            empty = {"sig": sig, "ts": now, "trades": [], "ticks": total_ticks, "files": len(files)}
            with self._replay_lock:
                self._replay_cache[cache_key] = empty
            return empty

        raw_trades: list[dict[str, Any]] = []
        if base_sym.upper() == "XAUUSD_I":
            gold_wm = normalize_gold_model(wm) if wm in GOLD_MODEL_CHOICES else "v5_pure"
            suite = AllWeatherPaperSuite(
                initial_capital_usd=1000.0,
                risk_multiplier=rm,
                engine_version="v5",
                wave_model=gold_wm,
            )
            for si, seg in enumerate(segs):
                if si > 0:
                    suite.reset_file_state()
                synth_bars: list[list[float]] = []
                cur_bar: dict[str, Any] | None = None
                last_min = -1
                cached_m1: dict[str, Any] = {"bias": 0, "label": "WARMING_UP", "support": None, "resistance": None}
                for ts, bid, ask in seg:
                    mid = 0.5 * (bid + ask)
                    min_ep = (int(ts) // 60) * 60
                    if cur_bar is None:
                        cur_bar = {"ts": float(min_ep), "o": mid, "h": mid, "l": mid, "c": mid}
                    elif min_ep > int(cur_bar["ts"]):
                        synth_bars.append([cur_bar["ts"], cur_bar["o"], cur_bar["h"], cur_bar["l"], cur_bar["c"], 1.0])
                        if len(synth_bars) > 200:
                            synth_bars = synth_bars[-200:]
                        cur_bar = {"ts": float(min_ep), "o": mid, "h": mid, "l": mid, "c": mid}
                    else:
                        if mid > cur_bar["h"]:
                            cur_bar["h"] = mid
                        if mid < cur_bar["l"]:
                            cur_bar["l"] = mid
                        cur_bar["c"] = mid
                    if min_ep != last_min:
                        last_min = min_ep
                        cached_m1 = (
                            analyze_m1_sr_context(synth_bars, server_now_ts=ts)
                            if len(synth_bars) >= 25
                            else _mini_m1_context(synth_bars)
                        )
                    suite.on_tick(ts=ts, bid=bid, ask=ask, m1_context=cached_m1)
                lt, lb, la = seg[-1]
                suite.close_all_open(ts=lt, bid=lb, ask=la, reason="eof_segment")
            raw_trades = list(suite.trades_closed)
        else:
            specs = load_alpari_specs(self.reports_dir / "alpari_wave_symbols_scan.json")
            spec = specs.get(base_sym, AlpariSymbolSpec(base_sym, "OTHER", 1.0, "USD", 2))
            raw_trades = []
            for seg in segs:
                if len(seg) < 30:
                    continue
                # Calibrate each continuous session segment causally from its opening ticks
                # (matches live startup calibration and prevents Friday $90 BTC spread from
                # poisoning Sunday $42 BTC spread across multi-day tick logs).
                cal_window = seg[: min(len(seg), 600)]
                spreads_obs = sorted(max(0.0, t[2] - t[1]) for t in cal_window if t[2] > t[1])
                ref_sp = spreads_obs[len(spreads_obs) // 2] if spreads_obs else 0.40
                # Anchor crypto calibration spread against brief Monday-open spikes (exact parity with live runner)
                sym_up = base_sym.upper()
                if sym_up == "BITCOIN_I" and ref_sp > 48.0:
                    ref_sp = 48.0
                elif sym_up == "ETHEREUM_I" and ref_sp > 1.75:
                    ref_sp = 1.75
                mid_t = cal_window[len(cal_window) // 2]
                mid_px = 0.5 * (mid_t[1] + mid_t[2])
                price_scale = max(ref_sp / GOLD_REF_SPREAD, 1e-5)
                usd_per_unit = spec.usd_per_price_unit(mid_px)
                lot_scale, q_vsnap_lot, _, _ = compute_risk_parity_lot_scale(
                    price_scale=price_scale,
                    usd_per_price_unit=usd_per_unit,
                    target_vsnap_sl_usd=GOLD_REF_SL_RISK_USD * rm,
                    volume_min=spec.volume_min,
                    volume_step=spec.volume_step,
                )
                allow_partial = q_vsnap_lot >= (2.0 * spec.volume_min - 1e-9)
                eng = NormalizedAllWeatherV5(
                    symbol=base_sym,
                    price_scale=price_scale,
                    usd_per_price_unit=usd_per_unit,
                    lot_scale=lot_scale,
                    digits=spec.digits,
                    volume_min=spec.volume_min,
                    volume_step=spec.volume_step,
                    initial_capital_usd=1000.0,
                    allow_partial_split=allow_partial,
                    risk_multiplier=1.0,  # risk_mult is baked into quantized risk-parity lot_scale
                    m5_risk_multiplier=rm,
                    wave_model=wm,
                )
                m1_bars: list[list[float]] = []
                cur_min: int | None = None
                bo = bh = bl = bc = 0.0
                cur_ctx: dict[str, Any] = {"bias": 0, "label": "INSUFFICIENT_M1", "support": None, "resistance": None, "atr_m1": 0.0}
                for ts, bid, ask in seg:
                    mid = 0.5 * (bid + ask)
                    m = (int(ts) // 60) * 60
                    if cur_min is None:
                        cur_min, bo, bh, bl, bc = m, mid, mid, mid, mid
                    elif m != cur_min:
                        m1_bars.append([float(cur_min), bo, bh, bl, bc, 1.0])
                        if len(m1_bars) > 220:
                            m1_bars = m1_bars[-220:]
                        cur_ctx = analyze_scale_free_m1_context(m1_bars)
                        cur_min, bo, bh, bl, bc = m, mid, mid, mid, mid
                    else:
                        if mid > bh:
                            bh = mid
                        if mid < bl:
                            bl = mid
                        bc = mid
                    eng.on_tick(ts=ts, bid=bid, ask=ask, m1_context=cur_ctx)
                lt, lb, la = seg[-1]
                eng.close_open(ts=lt, bid=lb, ask=la, reason="eof_segment")
                raw_trades.extend(eng.waves_closed)

        norm_trades: list[dict[str, Any]] = []
        out_sym = "XAUUSD_i_PAPER" if base_sym.upper() == "XAUUSD_I" else base_sym
        for tr in raw_trades:
            ts_str = str(tr.get("closed_utc") or tr.get("exit_utc") or "")
            ts_val = _parse_iso_ts(ts_str) or _safe_float(tr.get("closed_at", tr.get("exit_ts")), 0.0)
            if not ts_str and ts_val > 0:
                ts_str = datetime.fromtimestamp(ts_val, tz=timezone.utc).isoformat(timespec="seconds")
            norm_trades.append({
                "symbol": out_sym,
                "display_symbol": base_sym,
                "venue": "PAPER REPLAY",
                "side": str(tr.get("side") or "").upper(),
                "pnl_usd": round(_safe_float(tr.get("net_pnl_usd", tr.get("pnl_usd", 0.0)), 0.0), 2),
                "closed_utc": ts_str,
                "ts": ts_val,
                "entry": _safe_float(tr.get("avg_entry"), 0.0),
                "exit": _safe_float(tr.get("exit_price"), 0.0),
                "volume": _safe_float(tr.get("total_volume", tr.get("lot", 0.0)), 0.0),
            })
        norm_trades.sort(key=lambda x: (x["ts"], x["closed_utc"]))
        result = {"sig": sig, "ts": now, "trades": norm_trades, "ticks": total_ticks, "files": len(files)}
        with self._replay_lock:
            self._replay_cache[cache_key] = result
        return result

    def build_pnl_curve(
        self,
        symbol: str = "ALL",
        *,
        mode: str = "live",
        risk_mult: float = 1.0,
        wave_model: str = DEFAULT_WAVE_MODEL,
        supervisor: ProcessSupervisor | None = None,
    ) -> dict[str, Any]:
        """Build cumulative Profit/Loss curve for the champion or one champion symbol.

        Supports:
          - mode="live": the four champion engines on the demo account — closed
            round-trips from their own ``trader.log`` plus the broker's open
            positions. The 21 paper symbols are a different strategy and are
            not part of this curve.
          - mode="replay": exact V5 Paper Replay (`COMBO_AW_V5_24H`) on recorded
            real tick logs (`logs/s1_ticks_*.jsonl`)
        """
        sel = (symbol or "ALL").strip() or "ALL"
        sel_upper = sel.upper()
        mode_key = "replay" if str(mode or "live").strip().lower() == "replay" else "live"
        rm = max(0.5, min(3.0, _safe_float(risk_mult, 1.0)))
        wm = normalize_wave_model(wave_model)

        if mode_key == "replay":
            # Build symbol selector list using cached replays (replaying the
            # requested symbol on demand). Only the champion tape: the 21 paper
            # symbols are a different strategy and are no longer offered here.
            req_sym = sel
            req_upper = req_sym.upper()
            rm_key = f"{rm:.2g}"

            replay_symbols: list[tuple[str, str, str, str]] = [
                (spec["symbol"], spec["symbol"], f"{spec['label']} (champion tape)", "DEMO")
                for spec in CHAMPION_ENGINE_SPECS
            ]

            # Ensure requested symbol (or all recorded symbols if ALL) is replayed & cached
            if req_upper == "ALL":
                for _, base_s, _, _ in replay_symbols:
                    if _all_tick_files(self.logs_dir, base_s, max_files=0):
                        self._replay_symbol_v5(base_s, risk_mult=rm, wave_model=wm)
            else:
                self._replay_symbol_v5(req_sym, risk_mult=rm, wave_model=wm)

            per_symbol: list[dict[str, Any]] = []
            sym_entries: list[dict[str, Any]] = []
            all_replayed: list[dict[str, Any]] = []
            tot_tr = tot_w = tot_l = 0
            tot_pnl = 0.0
            tot_ticks = 0
            tot_files = 0

            for card_sym, base_s, nice_name, role in replay_symbols:
                with self._replay_lock:
                    cached = self._replay_cache.get((base_s.upper(), rm_key, wm))
                has_files = bool(_all_tick_files(self.logs_dir, base_s, max_files=0))
                trs = list(cached["trades"]) if cached is not None else []
                wins = sum(1 for t in trs if t["pnl_usd"] > 0)
                losses = sum(1 for t in trs if t["pnl_usd"] <= 0)
                pnl_s = round(sum(t["pnl_usd"] for t in trs), 2)
                c_ticks = int(cached.get("ticks", 0)) if cached is not None else 0
                c_files = int(cached.get("files", 0)) if cached is not None else 0
                if cached is not None:
                    all_replayed.extend(trs)
                    tot_tr += len(trs)
                    tot_w += wins
                    tot_l += losses
                    tot_pnl = round(tot_pnl + pnl_s, 2)
                    tot_ticks += c_ticks
                    tot_files += c_files
                sym_entries.append({
                    "symbol": card_sym,
                    "display_symbol": base_s,
                    "name": nice_name,
                    "role": role,
                    "venue": "V5 REPLAY",
                    "trades": len(trs),
                    "wins": wins,
                    "losses": losses,
                    "pnl_usd": pnl_s,
                    "cached": cached is not None,
                    "has_ticks": has_files,
                    "replayed_ticks": c_ticks,
                    "replayed_files": c_files,
                })

            all_replayed.sort(key=lambda x: (x["ts"], x["closed_utc"]))
            per_symbol.append({
                "symbol": "ALL",
                "display_symbol": "ALL",
                "name": "All Recorded Symbols",
                "role": "ALL",
                "venue": "V5 REPLAY",
                "trades": tot_tr,
                "wins": tot_w,
                "losses": tot_l,
                "pnl_usd": tot_pnl,
                "replayed_ticks": tot_ticks,
                "replayed_files": tot_files,
            })
            per_symbol.extend(sym_entries)

            if req_upper == "ALL":
                chosen = all_replayed
                sel_meta = per_symbol[0]
            else:
                # Match on the base symbol: XAU's replay trades are stamped
                # "XAUUSD_i_PAPER" internally, so comparing the card symbol
                # dropped every Gold trade.
                chosen = [t for t in all_replayed
                          if str(t.get("display_symbol") or t.get("symbol")).upper() == req_upper]
                sel_meta = next((x for x in sym_entries if x["symbol"].upper() == req_upper), per_symbol[0])

            realized_sum = round(sum(t["pnl_usd"] for t in chosen), 2)
            wins_cnt = sum(1 for t in chosen if t["pnl_usd"] > 0)
            losses_cnt = sum(1 for t in chosen if t["pnl_usd"] <= 0)
            points = self._build_equity_points(chosen, sel_meta=sel_meta, floating_diff=0.0)
            return {
                "mode": "replay",
                "risk_mult": rm,
                "wave_model": wm,
                "wave_model_label": WAVE_MODEL_LABELS[wm],
                "symbol": sel_meta["symbol"],
                "name": sel_meta["name"],
                "venue": f"V5 PAPER REPLAY · {WAVE_MODEL_LABELS[wm]} ({rm:.2g}x)",
                "role": sel_meta["role"],
                "replayed_ticks": int(sel_meta.get("replayed_ticks", 0)),
                "replayed_files": int(sel_meta.get("replayed_files", 0)),
                "summary": {
                    "total_pnl_usd": realized_sum,
                    "realized_pnl_usd": realized_sum,
                    "floating_pnl_usd": 0.0,
                    "trades": len(chosen),
                    "wins": wins_cnt,
                    "losses": losses_cnt,
                },
                "by_day": self._build_by_day_breakdown(chosen),
                "points": points,
                "trades_list": list(reversed(chosen[-200:])),
                "per_symbol": per_symbol,
            }

        # Champion-only live curve. The four demo engines are the account; the
        # 21 paper symbols are a different strategy and are no longer mixed in.
        # Closed round-trips come from the broker's deal history (Entry ->
        # Exit, net after costs) — the engine's trader.log carries only the
        # mother's leg, so it is the fallback when the EA cannot be asked. The
        # floating mark is the broker's still-open positions. Nothing is read
        # from the paper journals.
        from trade_mcp import champion_ledger as _cl
        champ = _cl.champion_closed_roundtrips(self.root)
        by_sym: dict[str, list[dict]] = {}
        for tr in champ["trades"]:
            sym = str(tr["symbol"])
            close_ts = float(tr.get("close_ts") or 0.0)
            open_ts = float(tr.get("open_ts") or 0.0)
            utc = (datetime.fromtimestamp(close_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                   if close_ts > 0 else "")
            by_sym.setdefault(sym.upper(), []).append({
                "symbol": sym, "display_symbol": sym, "venue": "MT5 DEMO",
                "side": str(tr.get("side") or "").upper(), "closed_utc": utc, "chart_time": utc,
                "ts": close_ts or open_ts or 0.0, "pnl_usd": float(tr.get("pnl_usd") or 0.0),
                "entry": _safe_float(tr.get("entry")), "exit": _safe_float(tr.get("exit")),
                "volume": _safe_float(tr.get("volume")), "ticket": tr.get("ticket"),
            })
        marks: dict[str, float] = {}
        for pos in champion_open_positions(self.root):
            _k = str(pos.get("symbol")).upper()
            marks[_k] = marks.get(_k, 0.0) + _safe_float(pos.get("profit"))
        by_sym["ALL"] = [row for rows in by_sym.values() for row in rows]
        marks["ALL"] = round(sum(marks.values()), 2)
        per_symbol: list[dict[str, Any]] = [{
            "symbol": "ALL", "display_symbol": "ALL", "name": "CHAMPION — هر چهار نماد", "role": "ALL",
            "venue": "MT5 DEMO", "trades": len(by_sym["ALL"]),
            "wins": sum(1 for t in by_sym["ALL"] if t["pnl_usd"] > 0),
            "losses": sum(1 for t in by_sym["ALL"] if t["pnl_usd"] <= 0),
            "realized_pnl_usd": round(sum(t["pnl_usd"] for t in by_sym["ALL"]), 2),
            "floating_pnl_usd": marks["ALL"],
            "pnl_usd": round(sum(t["pnl_usd"] for t in by_sym["ALL"]) + marks["ALL"], 2),
        }]
        for spec in CHAMPION_ENGINE_SPECS:
            sym = str(spec["symbol"])
            rows = by_sym.get(sym.upper(), [])
            realized = round(sum(t["pnl_usd"] for t in rows), 2)
            floating = round(marks.get(sym.upper(), 0.0), 2)
            per_symbol.append({
                "symbol": sym, "display_symbol": sym, "name": f"CHAMPION — {spec['label']}",
                "role": "DEMO", "venue": "MT5 DEMO", "trades": len(rows),
                "wins": sum(1 for t in rows if t["pnl_usd"] > 0),
                "losses": sum(1 for t in rows if t["pnl_usd"] <= 0),
                "realized_pnl_usd": realized, "floating_pnl_usd": floating,
                "pnl_usd": round(realized + floating, 2),
            })
        meta = next((m for m in per_symbol if m["symbol"].upper() == sel_upper), per_symbol[0])
        key = meta["symbol"].upper()
        chosen = sorted(by_sym.get(key, []), key=lambda t: (t["ts"], t.get("chart_time") or ""))
        return {
            "mode": "live", "risk_mult": rm, "symbol": meta["symbol"], "name": meta["name"],
            "venue": meta["venue"], "role": meta["role"],
            "history_status": "engine_log",
            "summary": {"total_pnl_usd": meta["pnl_usd"], **{k: meta[k] for k in
                        ("realized_pnl_usd", "floating_pnl_usd", "trades", "wins", "losses")}},
            "by_day": self._build_by_day_breakdown(chosen),
            "points": self._build_equity_points(chosen, sel_meta=meta, floating_diff=meta["floating_pnl_usd"] or 0.0),
            "trades_list": list(reversed(chosen[-200:])), "per_symbol": per_symbol,
        }

    @staticmethod
    def _build_by_day_breakdown(chosen: list[dict[str, Any]]) -> list[dict[str, Any]]:
        buckets: dict[str, dict[str, Any]] = {}
        for t in chosen:
            ts_str = str(t.get("closed_utc") or "")
            day = ts_str[:10] if len(ts_str) >= 10 else "UTC unverified"
            b = buckets.setdefault(day, {"day": day, "trades": 0, "wins": 0, "losses": 0, "pnl_usd": 0.0})
            pnl = float(t.get("pnl_usd") or 0.0)
            b["trades"] += 1
            if t.get("deal"):
                b["wins"] = b["losses"] = None  # Cash postings are not round trips.
            elif pnl > 0:
                b["wins"] += 1
            else:
                b["losses"] += 1
            b["pnl_usd"] = round(b["pnl_usd"] + pnl, 2)
        return [buckets[k] for k in sorted(buckets.keys())]

    @staticmethod
    def _build_equity_points(
        chosen: list[dict[str, Any]],
        *,
        sel_meta: dict[str, Any],
        floating_diff: float,
    ) -> list[dict[str, Any]]:
        points: list[dict[str, Any]] = []
        if not chosen and abs(floating_diff) < 0.01:
            return points
        start_ts = chosen[0]["ts"] if (chosen and chosen[0]["ts"] > 0) else time.time()
        points.append({
            "i": 0,
            "ts": start_ts,
            "time": "Start",
            "symbol": sel_meta.get("display_symbol") or sel_meta["symbol"],
            "venue": sel_meta["venue"],
            "side": "",
            "trade_pnl_usd": 0.0,
            "cum_pnl_usd": 0.0,
            "is_open": False,
        })
        cum = 0.0
        for idx, t in enumerate(chosen, start=1):
            cum = round(cum + t["pnl_usd"], 2)
            t_lbl = t["closed_utc"][5:16].replace("T", " ") if len(t["closed_utc"]) >= 16 else f"#{idx}"
            points.append({
                "i": idx,
                "ts": t["ts"],
                "time": t_lbl,
                "symbol": t.get("display_symbol") or t["symbol"],
                "venue": t["venue"],
                "side": t["side"],
                "trade_pnl_usd": t["pnl_usd"],
                "cum_pnl_usd": cum,
                "is_open": False,
            })
        if abs(floating_diff) >= 0.01:
            points.append({
                "i": len(points),
                "ts": time.time(),
                "time": "LIVE",
                "symbol": sel_meta.get("display_symbol") or sel_meta["symbol"],
                "venue": sel_meta["venue"],
                "side": "OPEN",
                "trade_pnl_usd": floating_diff,
                "cum_pnl_usd": round(cum + floating_diff, 2),
                "is_open": True,
            })
        return points

    def build_text_report(self, supervisor: ProcessSupervisor | None = None) -> str:
        """Build a clean, copy-paste-ready snapshot of every Studio section for review."""
        st = self.build_state(supervisor)

        def _usd(v: Any) -> str:
            x = _safe_float(v, 0.0)
            return f"+${x:,.2f}" if x > 0 else (f"-${abs(x):,.2f}" if x < 0 else "$0.00")

        g = st["gold"]
        m = st["multi"]
        sm = st["summary"]
        workers = (st.get("supervisor") or {}).get("workers") or {}

        # The four RUN workers are the CHAMPION traders, not the V5 gold /
        # 21-symbol engines: their trades live in their own logs + MT5 deals,
        # and the board below only covers the V5 paper world. Show the real
        # champion numbers instead of a report that reads all zeros
        # (2026-12-11 looked exactly like that while four engines were live).
        from trade_mcp import broker_clock as _bc
        from trade_mcp import champion_ledger as _cl

        _files_dir = _bc.resolve_files_dir(self.root)
        champ = {}
        for _worker, (_symbol, _subdir) in CHAMPION_ENGINE_LOGS.items():
            try:
                _r = _cl.build_ledger(self.root, "latest", _symbol,
                                      bool(_files_dir), _files_dir)
            except Exception as _exc:  # noqa: BLE001 - the report must still print
                _r = {"ok": False, "error": f"{type(_exc).__name__}: {_exc}"}
            champ[_worker] = (_symbol, _r)

        lines: list[str] = [
            f"=== ALL-WEATHER V5 STUDIO REPORT ({st['updated_utc']}) ===",
            f"Studio build: {self.studio_build}",
            (
                f"Workers: Gold={'RUN' if (workers.get('gold_demo') or {}).get('running') else 'OFF'} | "
                f"Brent={'RUN' if (workers.get('brent_demo') or {}).get('running') else 'OFF'} | "
                f"BTC={'RUN' if (workers.get('btc_demo') or {}).get('running') else 'OFF'} | "
                f"ETH={'RUN' if (workers.get('eth_demo') or {}).get('running') else 'OFF'} | "
                f"All-{len(ALL_STUDIO_SYMBOLS) - 1}={'RUN' if (workers.get('multi_paper') or {}).get('running') else 'OFF'} | "
                f"Recording Logs: {sm['recording_active_symbols']}/{sm['total_symbols']}"
            ),
            "",
            "[0] CHAMPION ENGINES (the four RUN workers above; live MT5 deals + engine log)",
        ]
        _off = None
        if _files_dir:
            try:
                _off = _bc.probe_ea_cached(_files_dir).get("server_offset_seconds")
            except Exception:  # noqa: BLE001
                _off = None
        lines.append(f"  clocks: log=UTC | تهران (UTC+3:30) | srv={_cl.offset_label(_off)} (broker server, measured)")
        for _worker, (_symbol, _r) in champ.items():
            _sm = (_r.get("summary") or {}) if isinstance(_r, dict) else {}
            _ea_r = (_r.get("ea") or {}) if isinstance(_r, dict) else {}
            lines.append(
                f"  {_symbol:11s} mothers={_sm.get('mothers_opened', 0)} "
                f"skipped={_sm.get('mothers_skipped', 0)} children={_sm.get('children_opened', 0)} "
                f"safety={_sm.get('safety_actions', 0)} close_err={_sm.get('close_errors', 0)} "
                f"(mt5-confirmed {_sm.get('close_errors_confirmed_by_mt5', 0)}) "
                f"outages={_sm.get('bridge_outages', 0)} deals={_sm.get('mt5_deals', 0)} "
                f"net={_usd(_sm.get('mt5_net_usd', 0.0))} | log-day={_r.get('day') or '-'}"
                + ("" if _ea_r.get("connected") else f" | EA: {_ea_r.get('reason') or 'not answering'}")
            )
        # The shadow question, answered in the same report: which mothers were
        # shadow-only in the last 24 h, why, and whether a clock shift would
        # have changed it. Best-effort: a failure never breaks the report.
        try:
            from trade_mcp.shadow_audit import shadow_audit

            _audit = shadow_audit(self.root, hours=24.0, files_dir=_files_dir)
            lines.append("  shadow-only mothers, last 24 h (why + session bucket):")
            _any = False
            for _sym, _e in (_audit.get("engines") or {}).items():
                for _sh in _e.get("shadows") or []:
                    _any = True
                    _b = _sh.get("bucket") or {}
                    _row = f"    {_sym:11s} {str(_sh.get('ts_utc'))[:16]} {_sh.get('why')}"
                    if isinstance(_b.get("London"), int) and isinstance(_b.get("NewYork"), int):
                        _row += f" | London {_b['London']:+d} NY {_b['NewYork']:+d}"
                    lines.append(_row)
            if not _any:
                lines.append("    none (no mother was refused in this window)")
            _c = next(iter((_audit.get("engines") or {}).values()), {}).get("clock") or {}
            if _c.get("host_minus_ea_seconds") is not None:
                lines.append(
                    f"  clock check: host vs EA {_c['host_minus_ea_seconds']:+.1f}s "
                    f"({'ok' if _c.get('agrees') else 'MISMATCH'})"
                    + (f" | last M1 bar {_c.get('last_m1_bar_utc')} "
                       f"({_c.get('last_bar_age_minutes'):+.1f} min)"
                       if _c.get("last_m1_bar_utc") else ""))
            # One line per trade the engine put on: opened -> who closed it.
            for _sym, _e in (_audit.get("engines") or {}).items():
                for _tl in _e.get("trade_lifecycle") or []:
                    _state = (f"closed {_tl['closed_utc']} by {_tl['closed_by']}"
                              if _tl.get("closed_utc") else "NO closing line in the log")
                    lines.append(f"  trade {_tl.get('ticket')} {_sym} "
                                 f"{_tl.get('opened_utc')} -> {_state}")
            # Trades that never closed are not in the deal history at all, so
            # they get their own line above the deals (2026-12-11).
            _op = _audit.get("open_positions") or {}
            if _op.get("status") == "verified":
                _orows = _op.get("rows") or []
                if not _orows:
                    lines.append("  still open (never closed): none")
                else:
                    lines.append(f"  still open (never closed): {len(_orows)} "
                                 f"(champion {_op.get('champion_open', 0)}, "
                                 f"other {_op.get('other_open', 0)})")
                    for _r in _orows:
                        lines.append(
                            f"    OPEN {_r.get('opened_utc')} {_r.get('symbol')} "
                            f"{_r.get('side')} vol={_r.get('volume')} magic={_r.get('magic')} "
                            f"ticket={_r.get('ticket')} profit={_r.get('profit')} "
                            f"({_r.get('age_hours')}h)"
                            + ("  CHAMPION" if _r.get("champion") else ""))
            _dl = _audit.get("deals") or {}
            if _dl.get("status") == "verified":
                _total = sum(v.get("deals", 0) for v in (_dl.get("per_symbol") or {}).values())
                lines.append(f"  broker deals last 24 h: {_total} "
                             + ", ".join(f"{k} {v['deals']} ({v['net_usd']:+.2f})"
                                         for k, v in (_dl.get("per_symbol") or {}).items()))
                if (_dl.get("other") or {}).get("deals"):
                    lines.append(f"  deals outside the champions (manual/other EA): "
                                 f"{_dl['other']['deals']} net {_dl['other']['net_usd']:+.2f}")
        except Exception as _exc:  # noqa: BLE001 - report must always print
            lines.append(f"  shadow-only audit: unavailable ({_exc})")
        lines += [
            "",
            "[1] GOLD (XAUUSD_i — MT5 DEMO)",
            (
                f"  Mode: {g['mode']} | Risk: {g['risk_mult']}x | Price: {g['price']} | "
                f"Account: {g['login'] or '-'} ({g['server'] or '-'})"
            ),
            (
                f"  Balance: ${g['balance_usd']:,.2f} | Equity: ${g['equity_usd']:,.2f} | "
                f"Session fills: {g['orders_filled']} | Rejected: {g['orders_rejected']} | Open: {g['open_count']} | "
                f"Account session P/L: {_usd(g['pnl_usd'])}"
            ),
        ]
        sh, deals = g["strategy_today"], g["broker_today"]
        net = _usd(deals["net_usd"]) if deals["net_usd"] is not None else "unverified"
        src = f" via {deals['source']}" if deals.get("source") else ""
        reason = ""
        if deals.get("reason") or deals.get("file_fallback"):
            reason = f" | reason: {deals.get('file_fallback') or deals.get('native_reason') or deals.get('reason')}"
        lines.append(f"  XAUUSD_i account Deals today UTC (incl. manual): {deals['status']}{src} | "
                     f"deals={deals['deals'] if deals['deals'] is not None else '?'} | net={net} | "
                     f"as of {deals.get('as_of_utc') or '-'}{reason}")
        # Every deal in all three clocks, so a broker-server stamp is never
        # compared against a Tehran stamp by eye (2026-12-11 confusion).
        _rows = st.get("_broker_rows") or deals.get("rows") or []
        if _rows:
            _row_off = deals.get("server_offset_seconds", _off)
            _lbl = deals.get("server_offset_label") or _cl.offset_label(_off)
            lines.append(f"  today's deals (log=UTC | tehran | srv {_lbl}):")
            for _d in _rows[:12]:
                _t = _bc.time_row(_d.get("ts"), server_offset=_off)
                lines.append(
                    f"    {_d.get('closed_utc', '')[:19].replace('T', ' ')} UTC | "
                    f"{(_t.get('tehran') or '')[11:]} تهران | {(_t.get('srv') or '')[11:]} srv | "
                    f"{_d.get('side')} {(_d.get('volume') if _d.get('volume') is not None else '?')} "
                    f"@ {_d.get('exit')} | {_usd(_d.get('pnl_usd'))}"
                )
        lines.append(f"  Gold strategy journal today UTC: {sh['trades']} closed / {_usd(sh['realized_usd'])} (not broker fills)")
        if g.get("daily_loss_halted"):
            lines.append(f"  WARNING: New entries blocked by UTC equity guard: {g['daily_guard']}")
        if g.get("saved_open_tickets"):
            lines.append(
                f"  STOPPED SNAPSHOT: {len(g['saved_open_tickets'])} broker ticket(s) from the last "
                "Gold report are NOT monitored; verify them in MT5. They are not counted as live positions."
            )
            for tkt in g["saved_open_tickets"]:
                lines.append(
                    f"    #{tkt.get('ticket')} {tkt.get('side')} {tkt.get('volume')} @ {tkt.get('entry')} "
                    f"(SL {tkt.get('sl')})"
                )

        lines.append("")
        lines.append("[2] STRATEGY JOURNALS BY UTC RECEIPT (Gold shadow + PAPER, not account P/L)")
        for b in st["time_buckets"]:
            lines.append(f"  {b['label']}: {_usd(b['pnl_usd'])} ({b['trades']} trades)")

        lines.append("")
        lines.append(f"[3] ALL {len(ALL_STUDIO_SYMBOLS)} SYMBOLS BOARD")
        for r in st["symbols_board"]:
            log_txt = f"SAVING {r['log_size_kb']}KB" if r["recording_active"] else (f"{r['log_size_kb']}KB" if r["log_file"] else "NO_LOG")
            rd = r.get("radar") or {}
            rd_st = str(rd.get("status") or "IDLE")
            win_lbl = str(rd.get("window_label") or "60s")
            mv_p = abs(_safe_float(rd.get("move_primary", rd.get("move_60s")), 0.0))
            nd_p = _safe_float(rd.get("need_primary", rd.get("need_60s")), 0.0)
            if rd_st == "SCANNING" and nd_p > 0:
                rd_txt = (
                    f"SCAN {int(rd.get('pct_to_trigger', 0))}% "
                    f"({win_lbl}={mv_p:.2f}/{nd_p:.2f} "
                    f"sp={_safe_float(rd.get('ref_spread'), 0.0):.2f})"
                )
            elif rd_st == "MARKET_CLOSED":
                rd_txt = "CLOSED"
            else:
                rd_txt = rd_st
            lines.append(
                f"  {r['symbol']:11s} | {r['role']:9s} | px={r['price']} | {rd_txt:30s} | "
                f"log={log_txt:15s} | trades={r['trades']:<3d} | PnL={_usd(r['pnl_usd'])} | "
                f"entry={r['entry_state']['status']} ticks={r['entry_state']['ticks_processed']} "
                f"recorded={r['entry_state']['ticks_recorded']} seeded_M1={r['entry_state']['seeded_m1_bars']}"
                + (f" | {rd_detail}" if (rd_detail := r["entry_state"].get("engine_detail")) else "")
            )

        lines.append("")
        lines.append(f"[4] OPEN POSITIONS ({len(st['open_positions'])})")
        if st["open_positions"]:
            for p in st["open_positions"]:
                tkt = f" #{p['ticket']}" if p.get("ticket") else ""
                pnl_s = "LIVE" if p.get("pnl_usd") is None else _usd(p["pnl_usd"])
                lines.append(
                    f"  {p['symbol']} [{p['venue']}{tkt}] {p['side']} {p['volume']:.2f} "
                    f"@ {p['entry']} | SL={p['sl']} | {pnl_s}"
                )
        else:
            lines.append("  None")

        lines.append("")
        feed = st["activity_feed"][:15]
        lines.append(f"[5] RECENT ORDERS & TRADES (last {len(feed)})")
        if feed:
            for ev in feed:
                t = str(ev.get("ts_utc") or ev.get("chart_time") or "")[:19].replace("T", " ")
                t += " UTC" if ev.get("ts_utc") else " MT5"
                val_s = _usd(ev["pnl_usd"]) if ev.get("pnl_usd") is not None else str(ev.get("kind") or "")
                lines.append(
                    f"  {t} | {ev['symbol']} [{ev['venue']}] {ev['side']} {ev['volume']:.2f} | {val_s} | {ev['detail']}"
                )
        else:
            lines.append("  None yet")

        if supervisor is not None:
            term_lines: list[str] = []
            for w in ("preflight", "gold_demo", "multi_paper"):
                wl = supervisor.get_logs(w)[-8:]
                if wl:
                    term_lines.append(f"  -- {w} --")
                    term_lines.extend(f"    {ln}" for ln in wl)
            if term_lines:
                lines.append("")
                lines.append("[6] TERMINAL LOG TAIL")
                lines.extend(term_lines)

        lines.append("")
        lines.append(
            f"PROFIT / LOSS: Gold {_usd(g['pnl_usd'])} | "
            f"NAS100+XAGUSD {_usd(m['proven_pnl_usd'])} | "
            f"All-{len(ALL_STUDIO_SYMBOLS) - 1} {_usd(m['all_pnl_usd'])} | "
            f"Total {_usd(sm['combined_pnl_usd'])} (Demo session + PAPER board; not account P/L)"
        )
        return "\n".join(lines)


def _live_session(root: Path, worker: str) -> str | None:
    try:
        return worker_session(root, worker)
    except OSError:
        return None  # An unreadable lock is not evidence of a live portfolio.


def close_paper_position(root: Path, body: dict[str, Any]) -> dict[str, Any]:
    """Queue a MANUAL close of a PAPER position on ONE symbol (never MT5).

    Writes one request line to logs/paper_close_requests.jsonl. The running
    multi-symbol engine polls it on quote-loop iterations and closes through its own
    close path — the result is journaled with reason=STUDIO_PAPER_CLOSE exactly
    like a normal engine close. A later strategy entry is a distinct position.
    Returns immediately; the close itself happens asynchronously in the engine.
    """
    sym = str(body.get("symbol") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_\- ]{1,40}", sym or ""):
        return {"ok": False, "error": "symbol required (letters/digits/spaces/_/-)"}
    known = {name for name, _nm, _role in ALL_STUDIO_SYMBOLS[1:]}   # gold stays on the MT5 DEMO path
    if sym not in known:
        return {"ok": False, "error": f"symbol {sym!r} is not a PAPER symbol"}
    session = _live_session(root, "multi_paper")
    if not session:
        return {"ok": False, "error": "موتور پیپر اجرا نیست؛ درخواست بستن ثبت نشد. پوزیشن‌های گزارش قبلی، تأیید معاملهٔ فعال نیستند."}
    if body.get("worker_session_id", session) != session:
        return {"ok": False, "error": "نشست موتور عوض شده است؛ صفحه را تازه کنید."}
    now = time.time()
    req = {
        "id": uuid.uuid4().hex,
        # Record exactly what the caller claimed. Writing `session` here invented a
        # worker id the browser never sent, so the journal could not explain why 27 of
        # 28 requests later died as `request_predates_worker`: they carried no claim at
        # all. The engine still accepts a null id when the request is newer than the
        # worker's start, so normal use is unchanged.
        "worker_session_id": body.get("worker_session_id") or None,
        "symbol": sym,
        "ts": now,
        "requested_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    try:
        paper_closes.append_row(root / "logs" / paper_closes.REQUESTS, req)
    except OSError as exc:
        return {"ok": False, "error": f"cannot write request file: {exc}"}
    return {
        "ok": True,
        "note": f"درخواست بستن {sym} ثبت شد؛ این تأیید بسته‌شدن نیست. تا ثبت خروج در ژورنال، معامله باز است و قیمت می‌تواند تغییر کند.",
        "status": "queued",
        "request": req,
    }


def close_gold_demo_positions(root: Path, *, expected_tickets: list[int] | None = None) -> dict[str, Any]:
    """Close engine-tracked MT5 DEMO gold tickets — ONLY via the Studio close button.

    Never automatic. Steps:
      1. Load the live gold V5 report; collect tracked open tickets.
      2. Connect to the LOCAL native MT5 bridge and verify the account is DEMO
         (assert_demo_account — hard, non-negotiable; real/unknown accounts abort everything).
      3. Close each tracked ticket through the same bridge path the live worker uses.
      4. Append one audit row per ticket to logs/gold_demo_v5_orders.jsonl (best effort).

    PAPER positions are never touched (no out-of-band close channel exists for them).
    """

    def _err(msg: str) -> dict[str, Any]:
        return {"ok": False, "error": msg, "closed": [], "results": []}

    root = Path(root)
    data = StudioDataReader(root, enable_mt5_history=False)._read_latest_snapshot("gold_demo_v5_live.json")
    if not data:
        return _err("Gold live report not found — Gold استارت نخورده یا گزارشی ثبت نشده است؛ بستن انجام نشد.")
    if data.get("dry_run") is not False:
        return _err("Gold در حالت DRY-RUN اجرا می‌شود؛ هیچ سفارش واقعی ارسال نمی‌شود. با --execute-demo استارت بزنید.")
    if (data.get("demo_only") is not True or data.get("symbol") != "XAUUSD_i"
            or data.get("mode") not in ("demo_live", "stopped")):
        return _err("گزارش مربوط به اجرای DEMO طلا نیست؛ بستن انجام نشد.")
    tickets = [t for t in (data.get("open_tickets") or []) if isinstance(t, dict)]
    if expected_tickets is not None and (not isinstance(expected_tickets, list) or
            {str(t) for t in expected_tickets} != {str(t.get("ticket")) for t in tickets}):
        return _err("فهرست تیکت‌ها بعد از تأیید عوض شده است؛ صفحه را تازه کنید.")
    if not tickets:
        return {"ok": True, "closed": [], "results": [], "note": "هیچ تیکت بازی در گزارش طلا نیست؛ چیزی برای بستن وجود ندارد."}

    logs_dir = root / "logs"
    bridge = None
    mt5 = None
    try:
        from trade_mcp.bridge.client import MT5
        from trade_mcp.bridge.native import NativeBridge
        from trade_mcp.config import Config, load_dotenv
        from trade_mcp.aw_demo_executor import assert_demo_account

        load_dotenv(root / ".env")
        cfg = Config.from_env()
        host_only = (urlparse(cfg.mcp_url).hostname or "").strip().lower()
        if not cfg.mcp_url or host_only not in ("127.0.0.1", "localhost", "::1"):
            return _err("Bridge محلی (127.0.0.1) نیست؛ بستن انجام نشد.")
        bridge = NativeBridge(url=cfg.mcp_url, token=cfg.mcp_token, timeout=10.0, default_symbol="XAUUSD_i")
        mt5 = MT5(bridge, default_symbol="XAUUSD_i")
        account = mt5.account_info(fresh=True)
        assert_demo_account(account)  # raises DemoSafetyError unless the account is a verified DEMO
    except Exception as exc:
        try:
            if mt5 is not None:
                mt5.close()
        except Exception:
            pass
        return _err(f"تأیید حساب DEMO ممکن نشد؛ هیچ تیکتی بسته نشد. ({type(exc).__name__}: {exc})")

    closed: list[int] = []
    results: list[dict[str, Any]] = []
    all_ok = True
    for t in tickets:
        entry: dict[str, Any] = {
            "ticket": t.get("ticket"),
            "side": str(t.get("side") or "").upper(),
            "volume": _safe_float(t.get("volume"), 0.0),
            "open_price": _safe_float(t.get("open_price"), 0.0),
        }
        try:
            ticket_i = int(t.get("ticket"))
        except (TypeError, ValueError):
            entry.update({"ok": False, "error": "bad_ticket"})
            results.append(entry)
            all_ok = False
            continue
        entry["ticket"] = ticket_i
        try:
            # A saved report alone cannot authorize a close on a different
            # account, another symbol, or an unrelated/manual position.
            current = mt5.account_info(fresh=True)
            assert_demo_account(current)
            reported = data.get("demo_account") or {}
            if str(current["login"]) != str(reported.get("login")) or current["server"] != reported.get("server"):
                raise ValueError("Demo account does not match the Gold report")
            pos = next((p for p in mt5.positions() if str(p.get("ticket")) == str(ticket_i)), None)
            if pos is None:
                entry.update({"ok": True, "status": "no_open_position"})
            elif (pos.get("symbol") != "XAUUSD_i" or not str(pos.get("comment") or "").startswith("aw5:")
                    or pos["comment"] != t.get("comment")):
                raise ValueError("not an owned Gold Demo position")
            else:
                res = mt5.close_position(ticket=ticket_i, volume=0.0)
                retcode = res.get("reported_retcode", res.get("retcode")) if isinstance(res, dict) else None
                if retcode in (10036, "10036"):
                    entry.update({"ok": True, "status": "already_closed", "retcode": retcode})
                elif retcode in (10009, "10009"):
                    entry.update({"ok": True, "status": "closed", "retcode": retcode})
                    closed.append(ticket_i)
                else:
                    raise ValueError(f"close not confirmed (retcode={retcode})")
        except Exception as exc:
            entry.update({"ok": False, "error": str(exc)})
            all_ok = False
        results.append(entry)
        try:
            logs_dir.mkdir(parents=True, exist_ok=True)
            row = {
                "ts_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "symbol": "XAUUSD_i",
                "action": ("STUDIO_CLOSE" if entry.get("status") == "closed" else
                           "STUDIO_ALREADY_FLAT" if entry.get("ok") else "STUDIO_CLOSE_ERROR"),
                "side": entry["side"],
                "volume": entry["volume"],
                "ticket": ticket_i,
                "open_price": entry["open_price"],
                "reason": "manual_studio_button",
                "detail": json.dumps({k: v for k, v in entry.items() if k not in ("side", "volume", "open_price")}, ensure_ascii=False),
            }
            with (logs_dir / "gold_demo_v5_orders.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        except Exception:
            pass  # audit trail is best-effort and must never block a close
    try:
        mt5.close()
    except Exception:
        pass
    return {
        "ok": all_ok,
        "closed": closed,
        "results": results,
        "error": None if all_ok else "برخی تیکت‌ها بسته نشدند؛ خروجی results را ببینید.",
        "note": f"{len(closed)} تیکت بسته شد." if closed else "هیچ تیکتی بسته نشد.",
    }


def create_studio_server(
    *,
    root: Path,
    host: str = "127.0.0.1",
    port: int = 8795,
    read_only: bool = False,
) -> tuple[ThreadingHTTPServer, StudioDataReader, ProcessSupervisor]:
    reader = StudioDataReader(root, enable_mt5_history=not read_only)
    supervisor = ProcessSupervisor(root, read_only=read_only)
    html_path = WEB_DIR / "studio.html"

    shutdown_started = threading.Event()

    def _shutdown_server(open_mt5: bool = False) -> None:
        """Stop workers and the HTTP listener from a helper thread.

        ``BaseHTTPRequestHandler`` runs on a ``serve_forever`` worker thread;
        calling ``server.shutdown()`` on that same thread would deadlock.

        ``open_mt5`` answers the shutdown: MetaTrader is what runs the EA, so it
        is reopened if it is closed instead of being left dead (2026-12-11).
        """
        if shutdown_started.is_set():
            return
        shutdown_started.set()
        try:
            supervisor.stop_all(timeout=4.0)
        except TypeError:  # a stop_all() with no budget argument still runs
            supervisor.stop_all()
        except Exception:  # noqa: BLE001 - shutdown must finish either way
            pass
        if open_mt5:
            with contextlib.suppress(Exception):
                from trade_mcp import mt5_terminal

                mt5_terminal.open_terminal()
        with contextlib.suppress(Exception):
            server.shutdown()

    class StudioHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            del format, args

        def _require_localhost(self) -> bool:
            client_ip = str(self.client_address[0] or "")
            if client_ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
                return True
            self._send_json(
                {"ok": False, "error": "Process controls are restricted to localhost."},
                status=HTTPStatus.FORBIDDEN,
            )
            return False

        def _send_bytes(self, body: bytes, content_type: str, status: int = 200) -> None:
            try:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                # Browser canceled/refreshed an in-flight request; harmless on localhost.
                return

        def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send_bytes(raw, "application/json; charset=utf-8", status=status)

        def do_GET(self) -> None:  # noqa: N802
            try:
                self._handle_get()
            except Exception as exc:
                self._send_json(
                    {"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                    status=HTTPStatus.INTERNAL_SERVER_ERROR,
                )

        def _handle_get(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            if path in ("/", "/index.html", "/studio"):
                if not html_path.is_file():
                    self._send_bytes(b"studio.html missing", "text/plain", status=500)
                    return
                self._send_bytes(html_path.read_bytes(), "text/html; charset=utf-8")
                return
            if path == "/api/shadow-audit":
                # Why were some mothers shadow-only in the last N hours: the
                # session bucket, the refusing filter, a clock cross-check and
                # the broker deals. Read-only (no order is ever sent).
                hrs = _safe_float((qs.get("hours") or ["24"])[0], 24.0)
                sym = (qs.get("symbol") or ["ALL"])[0]
                try:
                    from trade_mcp import broker_clock as _bc
                    from trade_mcp.shadow_audit import shadow_audit
                    self._send_json(shadow_audit(root, hours=hrs, symbol=sym,
                                                 files_dir=(_bc.resolve_files_dir(root) or "")))
                except Exception as exc:  # noqa: BLE001 - the tab must not 500
                    self._send_json({"ok": False, "error": str(exc)})
                return
            if path == "/api/autostart":
                # Cheap poll: what the boot autostart did + which engines run.
                st = supervisor.status() if supervisor is not None else {"workers": {}}
                mine = {"gold_demo", "brent_demo", "btc_demo", "eth_demo"}
                rows = autostart_rows(supervisor)
                self._send_json({
                    "ok": True,
                    "autostart": (getattr(supervisor, "autostart", {}) if supervisor else {}),
                    "workers": rows,
                    "counts": {"live": sum(1 for r in rows.values() if r.get("mode") == "live"),
                               "paper": sum(1 for r in rows.values() if r.get("mode") == "paper"),
                               "not_started": sum(1 for r in rows.values()
                                                  if r.get("mode") == "not started")},
                })
                return
            if path == "/api/state":
                self._send_json(reader.build_state(supervisor))
                return
            if path == "/api/paper-close":
                rid = (qs.get("id") or [""])[0]
                rows = reader.paper_closes.read(request_id=rid)
                if rows:
                    self._send_json(rows[0])
                else:
                    self._send_json({"ok": False, "error": "unknown request id"}, status=HTTPStatus.NOT_FOUND)
                return
            if path == "/api/chart":
                sym = (qs.get("symbol") or ["XAUUSD_i"])[0]
                self._send_json(reader.build_chart(sym))
                return
            if path == "/api/candles":
                sym = (qs.get("symbol") or ["XAUUSD_i"])[0]
                tf = (qs.get("tf") or ["M5"])[0]
                lim = int(_safe_float((qs.get("limit") or ["600"])[0], 600))
                self._send_json(reader.build_candles(sym, tf=tf, limit=lim))
                return
            if path == "/api/ticks":
                sym = (qs.get("symbol") or ["XAUUSD_i"])[0]
                lim = int(_safe_float((qs.get("limit") or ["900"])[0], 900))
                self._send_json(reader.build_ticks(sym, max_points=lim))
                return
            if path == "/api/whatif":
                sym = (qs.get("symbol") or ["XAUUSD_i"])[0]
                side = (qs.get("side") or ["BUY"])[0]
                ep = _safe_float((qs.get("entry_price") or ["0"])[0], 0.0)
                ets = _safe_float((qs.get("entry_ts") or ["0"])[0], 0.0)
                cts = _safe_float((qs.get("close_ts") or ["0"])[0], 0.0)
                vol = _safe_float((qs.get("volume") or ["0"])[0], 0.0)
                banked = _safe_float((qs.get("banked") or ["0"])[0], 0.0)
                self._send_json(reader.build_whatif(sym, side=side, entry_ts=ets, entry_price=ep, close_ts=cts, volume=vol, banked_pnl=banked))
                return
            if path == "/api/offline_symbols":
                self._send_json(reader.build_offline_symbols())
                return
            if path == "/api/offline_ticks":
                sym = (qs.get("symbol") or ["XAUUSD_i"])[0]
                f_raw = (qs.get("from") or [""])[0]
                t_raw = (qs.get("to") or [""])[0]
                lim = int(_safe_float((qs.get("max_points") or ["1500"])[0], 1500))

                def _as_epoch(v: str) -> float | None:
                    v = v.strip()
                    try:
                        return float(v)
                    except ValueError:
                        pass
                    parsed = _parse_iso_ts(v)
                    return parsed

                start_ts = _as_epoch(f_raw)
                end_ts = _as_epoch(t_raw)
                if start_ts is None or end_ts is None:
                    self._send_json({"ok": False, "error": "from/to must be epoch seconds or ISO8601"}, status=HTTPStatus.BAD_REQUEST)
                    return
                self._send_json(reader.build_offline_ticks(sym, start_ts=start_ts, end_ts=end_ts, max_points=lim))
                return
            if path == "/api/pnl_curve":
                sym = (qs.get("symbol") or ["ALL"])[0]
                mode = (qs.get("mode") or ["live"])[0]
                rm = _safe_float((qs.get("risk_mult") or ["1.0"])[0], 1.0)
                wm = normalize_wave_model((qs.get("model") or [DEFAULT_WAVE_MODEL])[0])
                self._send_json(reader.build_pnl_curve(sym, mode=mode, risk_mult=rm, wave_model=wm, supervisor=supervisor))
                return
            if path == "/api/champion":
                # The champion's own parameters + the positions the broker says
                # are still open. Read-only; nothing here sends an order.
                self._send_json(champion_params(root))
                return
            if path == "/api/champion-open":
                rows = champion_open_positions(root)
                self._send_json({"ok": True, "rows": rows,
                                 "count": len(rows),
                                 "note": "positions asked from MT5 (champion magics only)"})
                return
            if path == "/api/champion-ledger":
                from trade_mcp import champion_ledger as _cl

                fd = (os.environ.get("TRADE_MCP_FILES_DIR") or os.environ.get("FILES_DIR") or "").strip()
                if not fd:
                    try:
                        from trade_mcp.bridge.file import discover_files_dirs

                        found = discover_files_dirs()
                        fd = str(found[0]) if found else ""
                    except Exception:
                        fd = ""
                self._send_json(_cl.build_ledger(
                    root,
                    day=(qs.get("date") or [""])[0].strip(),
                    symbol=(qs.get("symbol") or ["ALL"])[0].strip(),
                    use_mt5=(qs.get("mt5") or ["1"])[0] != "0",
                    files_dir=fd,
                ))
                return
            if path == "/api/logs":
                worker = (qs.get("worker") or ["gold_demo"])[0]
                self._send_json({"worker": worker, "lines": supervisor.get_logs(worker)})
                return
            if path == "/api/engine-log":
                worker = (qs.get("worker") or ["btc_demo"])[0]
                lim = int(_safe_float((qs.get("limit") or ["400"])[0], 400))
                all_days = (qs.get("all") or ["0"])[0] in ("1", "true", "yes")
                self._send_json(champion_engine_log(root, worker, limit=lim,
                                                    supervisor=supervisor,
                                                    all_days=all_days))
                return
            if path == "/api/broker-clock":
                self._send_json(champion_broker_clock(root))
                return
            if path == "/api/report":
                txt = reader.build_text_report(supervisor)
                self._send_json({"ok": True, "report": txt})
                return
            if path == "/api/trade-report":
                sym = (qs.get("symbol") or ["XAUUSD_i"])[0]
                o_raw = (qs.get("open_ts") or [""])[0].strip()
                c_raw = (qs.get("close_ts") or [""])[0].strip()

                def _as_epoch(v: str) -> float | None:
                    try:
                        e = float(v)
                        if _math_isfinite(e) and e > 0.0:
                            return e
                    except (ValueError, TypeError):
                        pass
                    parsed_ts = _parse_iso_ts(v)
                    return parsed_ts

                open_e = _as_epoch(o_raw)
                if open_e is None:
                    self._send_json({"ok": False, "error": "open_ts must be epoch seconds or ISO8601"}, status=HTTPStatus.BAD_REQUEST)
                    return
                close_e = _as_epoch(c_raw) if c_raw else None
                self._send_json(reader.build_trade_report(sym, open_e, close_e))
                return
            self._send_json({"ok": False, "error": "not_found"}, status=HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/api/shutdown":
                if not self._require_localhost():
                    return
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    body = (json.loads(self.rfile.read(min(length, 4_096)).decode("utf-8"))
                            if length > 0 else {})
                except (ValueError, OSError):
                    body = {}
                keep_mt5 = bool((body or {}).get("keep_mt5", True))
                self._send_json({
                    "ok": True,
                    "shutting_down": True,
                    "reopens_mt5": keep_mt5,
                    "message": ("Studio workers and HTTP server are shutting down; "
                                "MetaTrader stays open (and is reopened if it was "
                                "closed) so the EA keeps running."
                                if keep_mt5 else
                                "Studio workers and HTTP server are shutting down."),
                })
                # Let the response flush before serve_forever() exits.
                threading.Timer(0.20, _shutdown_server,
                                kwargs={"open_mt5": keep_mt5}).start()
                return
            if parsed.path != "/api/control":
                self._send_json({"ok": False, "error": "not_found"}, status=HTTPStatus.NOT_FOUND)
                return
            if supervisor.read_only:
                self._send_json(
                    {"ok": False, "error": "Studio is running in read-only mode."},
                    status=HTTPStatus.FORBIDDEN,
                )
                return
            if not self._require_localhost():
                return
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(min(length, 16_384)) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
                if not isinstance(body, dict):
                    body = {}
            except json.JSONDecodeError:
                body = {}
            res = supervisor.handle_action(body)
            self._send_json(res, status=200 if res.get("ok") else 400)

    class ReusableThreadingHTTPServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

        def handle_error(self, request: Any, client_address: Any) -> None:
            import sys

            exc = sys.exc_info()[1]
            if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
                return
            super().handle_error(request, client_address)

    server = ReusableThreadingHTTPServer((host, int(port)), StudioHandler)
    return server, reader, supervisor
