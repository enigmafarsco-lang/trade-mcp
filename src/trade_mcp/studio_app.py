"""All-Weather V5 Live Trading Studio Backend (zero third-party dependencies).

Serves a real-time web Studio UI showing:
  - Gold (XAUUSD_i) MT5 Demo live balance, open tickets, orders, and session profit/loss,
  - All 12 non-Gold symbols live V5 paper trading & tick recording status,
  - Click-to-inspect live tick price charts (rebuilt directly from logs/s1_ticks_*.jsonl),
  - Clean time-window profit/loss breakdown (Last 5 Hours, Morning, Afternoon, Yesterday),
  - Live chronological order/trade feed + built-in 1-click Preflight / Start / Stop controls
    and real-time terminal log viewer (disabled automatically in read-only mode).
"""

from __future__ import annotations

import atexit
import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

WEB_DIR = Path(__file__).with_name("web")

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
)


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        x = float(val)
        return x if (x == x and abs(x) != float("inf")) else default
    except (TypeError, ValueError):
        return default


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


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
        return datetime.fromisoformat(txt).timestamp()
    except ValueError:
        return None


def _latest_tick_file(logs_dir: Path, symbol: str) -> Path | None:
    safe_sym = "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in symbol)
    matches = sorted(
        logs_dir.glob(f"s1_ticks_{safe_sym}*.jsonl"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return matches[0] if matches else None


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
        }
    tail = _tail_jsonl(p, max_lines=160, max_bytes=48_000)
    mids: list[float] = []
    last_bid = 0.0
    last_ask = 0.0
    for row in tail:
        b = _safe_float(row.get("bid"), 0.0)
        a = _safe_float(row.get("ask"), 0.0)
        if b > 0.0 and a >= b:
            last_bid, last_ask = b, a
            mids.append(0.5 * (b + a))
    # Downsample to 24 points for crisp table sparkline
    spark: list[float] = []
    if mids:
        step = max(1, len(mids) // 24)
        spark = [round(mids[i], 5) for i in range(0, len(mids), step)][-24:]
        if spark[-1] != round(mids[-1], 5):
            spark.append(round(mids[-1], 5))
    return {
        "has_log": True,
        "recording_active": age_sec <= 90.0,
        "file": p.name,
        "size_kb": size_kb,
        "age_sec": age_sec,
        "last_bid": last_bid,
        "last_ask": last_ask,
        "sparkline": spark,
    }


def _compute_time_buckets(trades: list[dict[str, Any]], *, ref_ts: float | None = None) -> list[dict[str, Any]]:
    """Group closed trades into simple human time windows (Last 5 Hours, Today Morning, Afternoon, Yesterday, Earlier)."""
    parsed: list[tuple[float, float]] = []
    for t in trades:
        pnl = _safe_float(t.get("net_pnl_usd", t.get("pnl_usd", 0.0)), 0.0)
        ts = _parse_iso_ts(t.get("closed_utc") or t.get("exit_utc") or t.get("recorded_utc") or t.get("ts"))
        if ts is not None:
            parsed.append((ts, pnl))
    if not parsed:
        return [
            {"label": "Last 5 Hours", "trades": 0, "pnl_usd": 0.0},
            {"label": "Latest Morning", "trades": 0, "pnl_usd": 0.0},
            {"label": "Latest Afternoon", "trades": 0, "pnl_usd": 0.0},
            {"label": "Previous Day", "trades": 0, "pnl_usd": 0.0},
        ]

    anchor = ref_ts if ref_ts is not None else max(x[0] for x in parsed)
    anchor_dt = datetime.fromtimestamp(anchor, tz=timezone.utc)
    day_str = anchor_dt.strftime("%Y-%m-%d")
    prev_day_str = datetime.fromtimestamp(anchor - 86400.0, tz=timezone.utc).strftime("%Y-%m-%d")

    last_5h = [p for ts, p in parsed if ts >= anchor - 5 * 3600.0]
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
    return buckets


class ProcessSupervisor:
    """Optional local worker manager allowing 1-click Preflight / Start / Stop from the Studio UI."""

    def __init__(self, root: Path, *, read_only: bool = False) -> None:
        self.root = root.resolve()
        self.read_only = bool(read_only)
        self._lock = threading.RLock()
        self._procs: dict[str, subprocess.Popen[str]] = {}
        self._logs: dict[str, deque[str]] = {
            "gold_demo": deque(maxlen=250),
            "multi_paper": deque(maxlen=250),
            "preflight": deque(maxlen=120),
        }
        self._meta: dict[str, dict[str, Any]] = {}
        atexit.register(self.stop_all)

    def _python_exe(self) -> str:
        venv_py = self.root / ".venv" / "bin" / "python"
        return str(venv_py) if venv_py.is_file() else sys.executable

    def _pump_output(self, worker: str, proc: subprocess.Popen[str]) -> None:
        buf = self._logs.setdefault(worker, deque(maxlen=250))
        if proc.stdout is None:
            return
        try:
            for line in proc.stdout:
                txt = line.rstrip("\r\n")
                if txt:
                    buf.append(txt)
        except Exception:
            pass
        finally:
            rc = proc.wait()
            with self._lock:
                if worker in self._meta:
                    self._meta[worker]["exit_code"] = rc
                    self._meta[worker]["stopped_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")

    def status(self) -> dict[str, Any]:
        with self._lock:
            out: dict[str, Any] = {"read_only": self.read_only, "workers": {}}
            for name in ("gold_demo", "multi_paper", "preflight"):
                proc = self._procs.get(name)
                alive = bool(proc is not None and proc.poll() is None)
                meta = dict(self._meta.get(name) or {})
                out["workers"][name] = {
                    "running": alive,
                    "pid": proc.pid if alive and proc is not None else None,
                    "started_utc": meta.get("started_utc"),
                    "exit_code": None if alive else meta.get("exit_code"),
                    "cmd_label": meta.get("cmd_label", ""),
                }
            return out

    def get_logs(self, worker: str) -> list[str]:
        with self._lock:
            return list(self._logs.get(worker, deque()))

    def start_worker(self, worker: str, cmd: list[str], *, cmd_label: str) -> dict[str, Any]:
        if self.read_only:
            return {"ok": False, "error": "Studio is in read-only mode"}
        with self._lock:
            existing = self._procs.get(worker)
            if existing is not None and existing.poll() is None:
                return {"ok": False, "error": f"{worker} is already running (pid {existing.pid})"}
            self._logs.setdefault(worker, deque(maxlen=250)).clear()
            self._logs[worker].append(f"[STUDIO] Launching: {cmd_label}")
            env = dict(os.environ)
            env["PYTHONUNBUFFERED"] = "1"
            proc = subprocess.Popen(
                cmd,
                cwd=str(self.root),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=env,
            )
            self._procs[worker] = proc
            self._meta[worker] = {
                "started_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "exit_code": None,
                "cmd_label": cmd_label,
            }
            t = threading.Thread(target=self._pump_output, args=(worker, proc), daemon=True)
            t.start()
            return {"ok": True, "worker": worker, "pid": proc.pid}

    def stop_worker(self, worker: str) -> dict[str, Any]:
        if self.read_only:
            return {"ok": False, "error": "Studio is in read-only mode"}
        with self._lock:
            proc = self._procs.get(worker)
            if proc is None or proc.poll() is not None:
                return {"ok": True, "worker": worker, "already_stopped": True}
            self._logs.setdefault(worker, deque(maxlen=250)).append(f"[STUDIO] Stopping {worker}...")
            with contextlib.suppress(Exception):
                proc.send_signal(signal.SIGINT)
        # Wait briefly outside lock so SIGINT graceful shutdown flushes JSON & closes handles
        try:
            proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(Exception):
                proc.terminate()
                proc.wait(timeout=2.0)
        if proc.poll() is None:
            with contextlib.suppress(Exception):
                proc.kill()
        return {"ok": True, "worker": worker, "stopped": True}

    def stop_all(self) -> None:
        for name in list(self._procs.keys()):
            with contextlib.suppress(Exception):
                proc = self._procs[name]
                if proc.poll() is None:
                    proc.terminate()

    def handle_action(self, body: dict[str, Any]) -> dict[str, Any]:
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
            cmd = [
                py,
                str(self.root / "scripts" / "daytrade_gold_demo_live.py"),
                "--risk-mult",
                f"{rm:.2g}",
                "--record",
            ]
            if not dry_run:
                cmd.append("--execute-demo")
            lbl = f"Gold {'DRY-RUN' if dry_run else 'MT5 DEMO LIVE'} ({rm:.2g}x + Record)"
            return self.start_worker("gold_demo", cmd, cmd_label=lbl)
        if action == "stop_gold":
            return self.stop_worker("gold_demo")
        if action == "start_multi":
            preset = str(body.get("preset") or "all").strip()
            if preset not in ("proven", "top4", "all"):
                preset = "all"
            cmd = [
                py,
                str(self.root / "scripts" / "daytrade_multi_symbol_live.py"),
                "--preset",
                preset,
                "--record",
            ]
            return self.start_worker("multi_paper", cmd, cmd_label=f"Multi-Symbol Paper (--preset {preset} + Record)")
        if action == "stop_multi":
            return self.stop_worker("multi_paper")
        return {"ok": False, "error": f"Unknown action: {action}"}


class StudioDataReader:
    """Aggregates live Gold Demo, Multi-Symbol Paper, Order Logs, and Tick Charts."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.reports_dir = self.root / "reports" / "paper_live"
        self.logs_dir = self.root / "logs"

    def _load_gold_snapshot(self) -> tuple[str, dict[str, Any] | None]:
        # Strictly load ONLY V5 reports — never pollute the V5 Studio with obsolete V2/V3/V4 files
        demo_p = self.reports_dir / "gold_demo_v5_live.json"
        demo_data = _read_json(demo_p)
        if demo_data is not None and str(demo_data.get("engine_version", "v5")).lower() == "v5":
            return "demo", demo_data
        for name in ("all_weather_live_v5.json", "all_weather_live_r2x.json", "all_weather_live.json"):
            p = self.reports_dir / name
            d = _read_json(p)
            if d is None:
                continue
            acct = d.get("account") or {}
            port = str(acct.get("portfolio") or "").upper()
            eng_ver = str(d.get("engine_version") or "").lower()
            if "V5" in port or eng_ver == "v5":
                return "paper_v5", d
        return "none", None

    def _load_multi_snapshot(self) -> dict[str, Any] | None:
        for name in ("multi_symbol_aw_v5_live.json", "multi_symbol_aw_v5_live_r2x.json"):
            d = _read_json(self.reports_dir / name)
            if d is None:
                continue
            schema = str(d.get("schema") or "").lower()
            eng_ver = str(d.get("engine_version") or "").lower()
            if "v5" in schema or eng_ver == "v5":
                return d
        return None

    def _load_scan_quotes(self) -> dict[str, float]:
        scan = _read_json(self.reports_dir / "alpari_wave_symbols_scan.json")
        if not scan:
            return {}
        out: dict[str, float] = {}
        rows = scan.get("candidates") or scan.get("symbols") or scan.get("top") or []
        if isinstance(rows, list):
            for r in rows:
                if isinstance(r, dict) and r.get("symbol"):
                    px = _safe_float(r.get("bid", r.get("price", 0.0)), 0.0)
                    if px > 0.0:
                        out[str(r["symbol"])] = px
        return out

    def build_state(self, supervisor: ProcessSupervisor | None = None) -> dict[str, Any]:
        now_ts = time.time()
        gold_source, gold_raw = self._load_gold_snapshot()
        multi_raw = self._load_multi_snapshot()
        scan_quotes = self._load_scan_quotes()
        gold_orders = _tail_jsonl(self.logs_dir / "gold_demo_v5_orders.jsonl", max_lines=80)
        multi_trades = _tail_jsonl(self.logs_dir / "multi_symbol_aw_v5_trades.jsonl", max_lines=120)

        # 1) Gold summary
        gold_tick = _symbol_tick_stats(self.logs_dir, "XAUUSD_i", now_ts=now_ts)
        gold_open: list[dict[str, Any]] = []
        gold_recent_trades: list[dict[str, Any]] = []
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
            sh = gold_raw.get("strategy_shadow") or {}
            ls = gold_raw.get("live_state") or {}
            gold_mode_label = "DRY-RUN" if gold_raw.get("dry_run") else "MT5 DEMO LIVE"
            if gold_raw.get("mode") == "stopped":
                gold_mode_label = "DEMO STOPPED"
            gold_login = da.get("login")
            gold_server = str(da.get("server") or "")
            gold_balance = round(_safe_float(da.get("balance_usd"), 0.0), 2)
            gold_equity = round(_safe_float(da.get("equity_usd"), gold_balance), 2)
            gold_pnl = round(_safe_float(da.get("session_pnl_usd"), 0.0), 2)
            gold_trades_cnt = int(sh.get("trades_count") or gold_raw.get("orders_filled") or 0)
            gold_orders_filled = int(gold_raw.get("orders_filled") or 0)
            gold_daily_halted = bool(gold_raw.get("daily_loss_halted", False))
            gold_risk_mult = _safe_float(gold_raw.get("risk_multiplier"), 1.0)
            gold_updated = gold_raw.get("updated_utc")
            if _safe_float(ls.get("bid"), 0.0) > 0.0:
                gold_bid = _safe_float(ls.get("bid"), gold_bid)
                gold_ask = _safe_float(ls.get("ask"), gold_ask)
            for t in gold_raw.get("open_tickets") or []:
                if isinstance(t, dict):
                    gold_open.append({
                        "symbol": "XAUUSD_i",
                        "venue": "MT5 DEMO",
                        "ticket": t.get("ticket"),
                        "side": str(t.get("side", "")).upper(),
                        "volume": _safe_float(t.get("volume"), 0.0),
                        "entry": _safe_float(t.get("open_price"), 0.0),
                        "sl": _safe_float(t.get("sl"), 0.0),
                        "engine": str(t.get("engine") or ""),
                        "pnl_usd": None,
                    })
            for tr in gold_raw.get("recent_trades") or []:
                if isinstance(tr, dict):
                    gold_recent_trades.append({"symbol": "XAUUSD_i", **tr})
        elif gold_source == "paper_v5" and gold_raw is not None:
            acct = gold_raw.get("account") or {}
            ls = gold_raw.get("live_state") or {}
            gold_mode_label = "V5 PAPER LIVE"
            gold_balance = round(_safe_float(acct.get("balance_usd"), 1000.0), 2)
            gold_equity = round(_safe_float(acct.get("equity_usd"), gold_balance), 2)
            gold_pnl = round(_safe_float(acct.get("net_profit_usd"), 0.0), 2)
            gold_trades_cnt = int(acct.get("trades_count") or 0)
            gold_risk_mult = _safe_float(acct.get("risk_multiplier"), 1.0)
            gold_updated = gold_raw.get("updated_utc")
            if _safe_float(ls.get("bid"), 0.0) > 0.0:
                gold_bid = _safe_float(ls.get("bid"), gold_bid)
                gold_ask = _safe_float(ls.get("ask"), gold_ask)
            for p in gold_raw.get("open_positions") or []:
                if isinstance(p, dict):
                    gold_open.append({
                        "symbol": "XAUUSD_i",
                        "venue": "PAPER",
                        "ticket": None,
                        "side": str(p.get("side", "")).upper(),
                        "volume": _safe_float(p.get("volume"), 0.0),
                        "entry": _safe_float(p.get("avg_entry"), 0.0),
                        "sl": _safe_float(p.get("stop"), 0.0),
                        "engine": str(p.get("engine_label") or p.get("engine") or ""),
                        "pnl_usd": round(_safe_float(p.get("pnl_usd"), 0.0), 2),
                    })
            for t in gold_raw.get("recent_trades") or []:
                if isinstance(t, dict):
                    gold_recent_trades.append({"symbol": "XAUUSD_i", **t})

        # 2) Multi-Symbol (All 12 non-Gold symbols) summary + unified 13-symbol board
        multi_symbols_map = (multi_raw or {}).get("symbols") or {}
        multi_open: list[dict[str, Any]] = []
        proven_pnl = 0.0
        all_non_gold_pnl = 0.0
        non_gold_trades = 0
        recording_symbols_count = 1 if gold_tick["recording_active"] else 0

        board: list[dict[str, Any]] = [
            {
                "symbol": "XAUUSD_i",
                "name": "Gold",
                "role": "DEMO",
                "mode": gold_mode_label,
                "price": gold_bid,
                "trades": gold_trades_cnt,
                "open_count": len(gold_open),
                "pnl_usd": gold_pnl,
                "recording_active": gold_tick["recording_active"],
                "log_file": gold_tick["file"],
                "log_size_kb": gold_tick["size_kb"],
                "sparkline": gold_tick["sparkline"],
            }
        ]

        for sym, nice_name, default_role in ALL_STUDIO_SYMBOLS[1:]:
            tstat = _symbol_tick_stats(self.logs_dir, sym, now_ts=now_ts)
            if tstat["recording_active"]:
                recording_symbols_count += 1
            sdata = multi_symbols_map.get(sym) if isinstance(multi_symbols_map, dict) else None
            acct = (sdata or {}).get("account") or {}
            q = (sdata or {}).get("quote") or {}
            price = _safe_float(q.get("bid"), tstat["last_bid"]) or scan_quotes.get(sym, 0.0)
            pnl = round(_safe_float(acct.get("net_profit_usd"), 0.0) + _safe_float(acct.get("floating_pnl_usd"), 0.0), 2)
            tcnt = int(acct.get("trades_count") or 0)
            role_txt = str((sdata or {}).get("role") or default_role).upper()
            opens_here = (sdata or {}).get("open_positions") or []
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
                    })
            if role_txt == "PROVEN":
                proven_pnl = round(proven_pnl + pnl, 2)
            all_non_gold_pnl = round(all_non_gold_pnl + pnl, 2)
            non_gold_trades += tcnt
            board.append({
                "symbol": sym,
                "name": nice_name,
                "role": role_txt,
                "mode": "PAPER LIVE" if sdata is not None else "IDLE",
                "price": price,
                "trades": tcnt,
                "open_count": len(opens_here),
                "pnl_usd": pnl,
                "recording_active": tstat["recording_active"],
                "log_file": tstat["file"],
                "log_size_kb": tstat["size_kb"],
                "sparkline": tstat["sparkline"],
            })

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
        all_closed_trades: list[dict[str, Any]] = list(gold_recent_trades) + list(multi_trades)
        for tr in all_closed_trades[-60:]:
            pnl = round(_safe_float(tr.get("net_pnl_usd", tr.get("pnl_usd", 0.0)), 0.0), 2)
            feed.append({
                "ts_utc": str(tr.get("closed_utc") or tr.get("recorded_utc") or ""),
                "symbol": str(tr.get("symbol") or "XAUUSD_i"),
                "venue": "PAPER",
                "kind": "WIN" if pnl > 0 else "LOSS",
                "side": str(tr.get("side") or "").upper(),
                "volume": _safe_float(tr.get("total_volume", tr.get("lot", 0.0)), 0.0),
                "price": _safe_float(tr.get("exit_price", 0.0), 0.0),
                "pnl_usd": pnl,
                "detail": f"{tr.get('avg_entry', '')} -> {tr.get('exit_price', '')}",
            })
        feed.sort(key=lambda x: x.get("ts_utc", ""), reverse=True)

        return {
            "updated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "gold": {
                "source": gold_source,
                "mode": gold_mode_label,
                "symbol": "XAUUSD_i",
                "login": gold_login,
                "server": gold_server,
                "risk_mult": gold_risk_mult,
                "price": gold_bid,
                "spread": round(max(0.0, gold_ask - gold_bid), 2),
                "balance_usd": gold_balance,
                "equity_usd": gold_equity,
                "pnl_usd": gold_pnl,
                "trades": gold_trades_cnt,
                "orders_filled": gold_orders_filled,
                "daily_loss_halted": gold_daily_halted,
                "open_count": len(gold_open),
                "updated_utc": gold_updated,
            },
            "multi": {
                "active": multi_raw is not None,
                "preset": (multi_raw or {}).get("preset", "all"),
                "updated_utc": (multi_raw or {}).get("updated_utc"),
                "proven_pnl_usd": proven_pnl,
                "all_pnl_usd": all_non_gold_pnl,
                "trades": non_gold_trades,
                "open_count": len(multi_open),
            },
            "summary": {
                "combined_pnl_usd": round(gold_pnl + proven_pnl, 2),
                "recording_active_symbols": recording_symbols_count,
                "total_symbols": len(ALL_STUDIO_SYMBOLS),
                "total_open_positions": len(gold_open) + len(multi_open),
            },
            "open_positions": gold_open + multi_open,
            "symbols_board": board,
            "time_buckets": _compute_time_buckets(all_closed_trades),
            "activity_feed": feed[:50],
            "supervisor": supervisor.status() if supervisor is not None else {"read_only": True, "workers": {}},
        }

    def build_chart(self, symbol: str, *, max_points: int = 240) -> dict[str, Any]:
        """Return live tick price points + trade entry/exit markers for any symbol."""
        sym = symbol.strip() or "XAUUSD_i"
        p = _latest_tick_file(self.logs_dir, sym)
        points: list[dict[str, Any]] = []
        if p is not None:
            rows = _tail_jsonl(p, max_lines=1200, max_bytes=262_144)
            step = max(1, len(rows) // max(40, max_points))
            for i in range(0, len(rows), step):
                r = rows[i]
                b = _safe_float(r.get("bid"), 0.0)
                a = _safe_float(r.get("ask"), 0.0)
                ts = _safe_float(r.get("ts"), 0.0)
                if b > 0.0 and a >= b and ts > 0.0:
                    points.append({
                        "ts": ts,
                        "time": datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%H:%M:%S"),
                        "price": round(0.5 * (b + a), 5),
                    })
            if rows:
                last_r = rows[-1]
                lb, la, lts = _safe_float(last_r.get("bid")), _safe_float(last_r.get("ask")), _safe_float(last_r.get("ts"))
                if lb > 0 and la >= lb and lts > 0 and (not points or points[-1]["ts"] != lts):
                    points.append({
                        "ts": lts,
                        "time": datetime.fromtimestamp(lts, tz=timezone.utc).strftime("%H:%M:%S"),
                        "price": round(0.5 * (lb + la), 5),
                    })

        # Collect matching markers from trade & Demo order logs
        markers: list[dict[str, Any]] = []
        if points:
            t_min, t_max = points[0]["ts"], points[-1]["ts"]
            if sym.upper() == "XAUUSD_I":
                demo_orders = _tail_jsonl(self.logs_dir / "gold_demo_v5_orders.jsonl", max_lines=100)
                for row in demo_orders:
                    act = str(row.get("action") or "")
                    if "OPEN" not in act and "CLOSE" not in act:
                        continue
                    ots = _parse_iso_ts(row.get("ts_utc"))
                    px = _safe_float(row.get("open_price", row.get("price", 0.0)), 0.0)
                    if ots is not None and px > 0.0 and t_min <= ots <= t_max:
                        markers.append({
                            "ts": ots,
                            "price": px,
                            "side": str(row.get("side") or "").upper(),
                            "pnl_usd": 1.0 if "OPEN" in act else 0.0,
                        })
            multi_tr = _tail_jsonl(self.logs_dir / "multi_symbol_aw_v5_trades.jsonl", max_lines=100)
            for tr in multi_tr:
                if str(tr.get("symbol") or "").upper() != sym.upper():
                    continue
                cts = _parse_iso_ts(tr.get("closed_utc"))
                if cts is not None and t_min <= cts <= t_max:
                    pnl = _safe_float(tr.get("net_pnl_usd"), 0.0)
                    markers.append({
                        "ts": cts,
                        "price": _safe_float(tr.get("exit_price"), 0.0),
                        "side": str(tr.get("side") or "").upper(),
                        "pnl_usd": round(pnl, 2),
                    })

        return {
            "symbol": sym,
            "file": p.name if p is not None else None,
            "count": len(points),
            "points": points[-max_points:],
            "markers": markers,
        }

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

        lines: list[str] = [
            f"=== ALL-WEATHER V5 STUDIO REPORT ({st['updated_utc']}) ===",
            (
                f"Workers: Gold={'RUN' if (workers.get('gold_demo') or {}).get('running') else 'OFF'} | "
                f"12-Symbols={'RUN' if (workers.get('multi_paper') or {}).get('running') else 'OFF'} | "
                f"Recording Logs: {sm['recording_active_symbols']}/{sm['total_symbols']}"
            ),
            "",
            "[1] GOLD (XAUUSD_i — MT5 DEMO)",
            (
                f"  Mode: {g['mode']} | Risk: {g['risk_mult']}x | Price: {g['price']} | "
                f"Account: {g['login'] or '-'} ({g['server'] or '-'})"
            ),
            (
                f"  Balance: ${g['balance_usd']:,.2f} | Equity: ${g['equity_usd']:,.2f} | "
                f"Orders Filled: {g['orders_filled']} | Open: {g['open_count']} | "
                f"Trades: {g['trades']} | Profit/Loss: {_usd(g['pnl_usd'])}"
            ),
        ]
        if g.get("daily_loss_halted"):
            lines.append("  WARNING: Daily loss limit reached — new entries paused.")

        lines.append("")
        lines.append("[2] TIME PERIOD PROFIT / LOSS")
        for b in st["time_buckets"]:
            lines.append(f"  {b['label']}: {_usd(b['pnl_usd'])} ({b['trades']} trades)")

        lines.append("")
        lines.append("[3] ALL 13 SYMBOLS BOARD")
        for r in st["symbols_board"]:
            log_txt = f"SAVING {r['log_size_kb']}KB" if r["recording_active"] else (f"{r['log_size_kb']}KB" if r["log_file"] else "NO_LOG")
            lines.append(
                f"  {r['symbol']:11s} | {r['role']:6s} | px={r['price']} | log={log_txt:14s} | "
                f"trades={r['trades']:<3d} | PnL={_usd(r['pnl_usd'])}"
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
                t = str(ev.get("ts_utc") or "")[:19].replace("T", " ")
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
            f"All-12 {_usd(m['all_pnl_usd'])} | "
            f"Total {_usd(sm['combined_pnl_usd'])}"
        )
        return "\n".join(lines)


def create_studio_server(
    *,
    root: Path,
    host: str = "127.0.0.1",
    port: int = 8795,
    read_only: bool = False,
) -> tuple[ThreadingHTTPServer, StudioDataReader, ProcessSupervisor]:
    reader = StudioDataReader(root)
    supervisor = ProcessSupervisor(root, read_only=read_only)
    html_path = WEB_DIR / "studio.html"

    class StudioHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            del format, args

        def _send_bytes(self, body: bytes, content_type: str, status: int = 200) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send_bytes(raw, "application/json; charset=utf-8", status=status)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            if path in ("/", "/index.html", "/studio"):
                if not html_path.is_file():
                    self._send_bytes(b"studio.html missing", "text/plain", status=500)
                    return
                self._send_bytes(html_path.read_bytes(), "text/html; charset=utf-8")
                return
            if path == "/api/state":
                self._send_json(reader.build_state(supervisor))
                return
            if path == "/api/chart":
                sym = (qs.get("symbol") or ["XAUUSD_i"])[0]
                self._send_json(reader.build_chart(sym))
                return
            if path == "/api/logs":
                worker = (qs.get("worker") or ["gold_demo"])[0]
                self._send_json({"worker": worker, "lines": supervisor.get_logs(worker)})
                return
            if path == "/api/report":
                txt = reader.build_text_report(supervisor)
                self._send_json({"ok": True, "report": txt})
                return
            self._send_json({"ok": False, "error": "not_found"}, status=HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path != "/api/control":
                self._send_json({"ok": False, "error": "not_found"}, status=HTTPStatus.NOT_FOUND)
                return
            if supervisor.read_only:
                self._send_json(
                    {"ok": False, "error": "Studio is running in read-only mode."},
                    status=HTTPStatus.FORBIDDEN,
                )
                return
            client_ip = str(self.client_address[0] or "")
            if client_ip not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
                self._send_json(
                    {"ok": False, "error": "Process controls are restricted to localhost."},
                    status=HTTPStatus.FORBIDDEN,
                )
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

    server = ReusableThreadingHTTPServer((host, int(port)), StudioHandler)
    return server, reader, supervisor
