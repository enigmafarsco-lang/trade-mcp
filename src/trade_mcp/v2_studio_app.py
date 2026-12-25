"""Read-only FROZEN_V2 trading studio backend (ORDERS=0, no broker connection).

Serves the Studio layout/CSS (src/trade_mcp/web/studio.html) with 100% FROZEN_V2
pre-registered engine data computed from real bid/ask tick files. Only this
motor is served; no other motors, broker or order code exists here.
"""

from __future__ import annotations

import argparse
import gzip
import json
import subprocess
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from trade_mcp.candle_replay import (
    MAX_LOCAL_TICKS,
    discover_local_tick_files,
    load_local_tick_files,
)
from trade_mcp.motors import _norm_ticks, _resample_1s
from trade_mcp.v2_prereg_engine import FROZEN_V2, HASH_V2, PIP, run_frozen_v2_engine

TF_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400}
ARMS = ("A", "B")
WEB = Path(__file__).resolve().parent / "web" / "studio.html"


def _utc(ts: float | int) -> str:
    return datetime.fromtimestamp(int(ts), timezone.utc).isoformat()


def _hhmm(ts: float | int) -> str:
    return datetime.fromtimestamp(int(ts), timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _agg_candles(rows: list[tuple[float, float, float]], tf_sec: int,
                 limit: int = 600) -> list[dict[str, float]]:
    """Aggregate 1s (ts, bid, ask) rows into bid OHLC candles."""
    if not rows:
        return []
    buckets: dict[int, list[float]] = {}
    spread: dict[int, float] = {}
    for ts, bid, ask in rows:
        k = int(ts) // tf_sec * tf_sec
        b = buckets.setdefault(k, [bid, bid, bid, bid])
        if bid < b[2]:
            b[2] = bid
        if bid > b[1]:
            b[1] = bid
        b[3] = bid
        spread[k] = ask - bid
    out = [{"t": k, "o": v[0], "h": v[1], "l": v[2], "c": v[3], "sp": spread[k]}
           for k, v in sorted(buckets.items())]
    return out[-limit:] if limit > 0 else out


class FrozenV2Studio:
    """Loads real tick files once and serves every Studio tab from FROZEN_V2."""

    def __init__(self, *, root: Path, tick_dirs: list[Path], max_ticks: int = MAX_LOCAL_TICKS,
                 symbol: str = "all", contract_value: float = 100.0, arm: str = "A") -> None:
        self.root = root
        self.tick_dirs = [d.expanduser().resolve() for d in tick_dirs]
        self.max_ticks = max_ticks
        self.symbol_filter = symbol if symbol.lower() != "all" else None
        self.contract_value = contract_value
        self.default_arm = arm.upper() if arm.upper() in ARMS else "A"
        self.files: list[Path] = []
        self.rows: list[tuple[float, float, float]] = []
        self.tick_count = 0
        self.load_error = ""
        self.arms: dict[str, dict[str, Any]] = {}
        self.candle_cache: dict[tuple[str, str, int], list[dict[str, float]]] = {}
        self.archive_sources: dict[str, list[dict[str, float]]] = {}
        self.load()

    def load(self) -> None:
        paths = discover_local_tick_files(
            Path.home(), extra_dirs=self.tick_dirs or None,
            only_extra_dirs=bool(self.tick_dirs), symbol=self.symbol_filter or None,
        )
        self.files = list(dict.fromkeys(paths))
        if not self.files:
            self.load_error = "no local bid/ask tick files found"
            return
        ticks = load_local_tick_files(self.files, max_ticks=self.max_ticks)
        self.tick_count = len(ticks)
        self.rows = _resample_1s(_norm_ticks([(t.ts, t.bid, t.ask) for t in ticks]))
        for arm in ARMS:
            res = run_frozen_v2_engine(self.rows, arm=arm, lot=0.01)
            res["_points"] = self._pnl_points(arm, res)
            res["_pairs"] = self._pairs(res)
            self.arms[arm] = res
        for path in self.files:
            try:
                opener = gzip.open if path.suffix.lower() == ".gz" else open
                with opener(path, "rt", encoding="utf-8-sig") as fh:
                    lines = [ln for ln in fh if ln.strip()]
                raw: list[tuple[float, float, float]] = []
                for ln in lines:
                    parts = ln.strip().split(",")
                    if len(parts) < 3:
                        continue
                    try:
                        raw.append((float(parts[0]), float(parts[1]), float(parts[2])))
                    except ValueError:
                        continue
                if raw:
                    key = "/".join(path.parts[-3:]) if len(path.parts) >= 3 else path.name
                    self.archive_sources[key] = _agg_candles(
                        _resample_1s(_norm_ticks(raw)), 900, 0)
            except (OSError, UnicodeError):
                continue

    @staticmethod
    def _pairs(res: dict[str, Any]) -> list[dict[str, Any]]:
        return [{"open_ts": int(leg["entry_ts"]), "close_ts": int(leg["exit_ts"]),
                 "open_price": float(leg["entry"]), "close_price": float(leg["exit"]),
                 "side": str(leg["side"]).upper(), "pnl_usd": float(leg["net_pnl_usd"]),
                 "delta_pips": float(leg["delta_pips"]), "close_reason": leg["close_reason"],
                 "month": leg["month"], "hold_min": leg["hold_min"]}
                for leg in res.get("legs", [])]

    @staticmethod
    def _pnl_points(arm: str, res: dict[str, Any]) -> list[dict[str, Any]]:
        legs = sorted(res.get("legs", []), key=lambda r: int(r["exit_ts"]))
        pts: list[dict[str, Any]] = [{"i": 0, "time": "START", "symbol": f"FROZEN_V2/{arm}",
                                      "side": "", "trade_pnl_usd": 0.0, "cum_pnl_usd": 0.0,
                                      "is_open": False}]
        cum = 0.0
        for i, leg in enumerate(legs, 1):
            cum = round(cum + float(leg["net_pnl_usd"]), 2)
            pts.append({"i": i, "time": _hhmm(leg["exit_ts"]),
                        "symbol": f"FROZEN_V2/{arm}", "side": str(leg["side"]).upper(),
                        "trade_pnl_usd": float(leg["net_pnl_usd"]), "cum_pnl_usd": cum,
                        "is_open": False})
        return pts

    def _candles(self, arm: str, tf: str, limit: int) -> list[dict[str, float]]:
        tf = tf if tf in TF_SECONDS else "M5"
        key = (arm, tf, limit)
        if key not in self.candle_cache:
            self.candle_cache[key] = _agg_candles(self.rows, TF_SECONDS[tf], limit)
        return self.candle_cache[key]

    def _arm_state(self, arm: str) -> dict[str, Any]:
        res = self.arms[arm]
        s = res["summary"]
        last = self.rows[-1] if self.rows else (0.0, 0.0, 0.0)
        price = round((last[1] + last[2]) / 2, 3)
        closes = [r["c"] for r in self._candles(arm, "M5", 80)]
        spark = closes[-20:]
        slope = round(closes[-1] - closes[-2], 3) if len(closes) >= 2 else 0.0
        return {
            "symbol": f"FROZEN_V2/{arm}",
            "name": "Arm A (ICDF δ)" if arm == "A" else "Arm B (TP 50p)",
            "role": "PROVEN", "mode": f"ARM {arm}", "running": True,
            "price": price, "slope_pct_min": slope, "accel": 0.0,
            "sparkline": spark,
            "radar": {"status": "SCANNING", "pct_to_trigger": 100,
                      "window_label": "FROZEN_V2", "move_primary": 0, "need_primary": 0,
                      "ref_spread": 0.15},
            "recording_active": True,
            "log_size_kb": round(len(self.rows) * 18 / 1024, 1),
            "log_file": "real bid/ask ticks",
            "trades": s["n_legs"], "pnl_usd": s["net_usd"],
        }

    def state(self, arm: str) -> dict[str, Any]:
        res = self.arms[arm]
        s = res["summary"]
        buckets = [{"label": m["month"], "trades": m["n_legs"], "pnl_usd": m["net_usd"]}
                   for m in res["monthly"]]
        legs = sorted(res.get("legs", []), key=lambda r: int(r["exit_ts"]), reverse=True)
        feed = [{"ts_utc": leg["close_time_utc"], "symbol": f"FROZEN_V2/{arm}",
                 "side": str(leg["side"]).upper(), "volume": 0.01,
                 "venue": "REPLAY", "kind": leg["close_reason"],
                 "detail": f"{leg['side']} · {leg['entry']} → {leg['exit']} · δ={leg['delta_pips']}p · {leg['close_reason']} · {leg['hold_min']:.1f} min",
                 "pnl_usd": leg["net_pnl_usd"]} for leg in legs[:40]]
        return {
            "updated_utc": datetime.now(timezone.utc).isoformat(),
            "studio_build": self._build(),
            "summary": {
                "motor": f"FROZEN_V2 · Arm {arm}",
                "arm": arm, "config_hash": HASH_V2, "verdict": res["verdict"],
                "net_usd": s["net_usd"], "pf_legs": s["pf_legs"], "pf_baskets": s["pf_baskets"],
                "win_rate_pct": s["wr_leg_pct"], "trades": s["n_legs"], "baskets": s["n_baskets"],
                "max_dd_usd": s["maxdd_closed"], "worst_float_usd": s["worst_floating_open"],
                "quotes": self.tick_count, "ticks_1s": len(self.rows),
                "range_utc": res["range_utc"], "orders": 0,
            },
            "time_buckets": buckets,
            "symbols_board": [self._arm_state(a) for a in ARMS],
            "open_positions": [],  # read-only replay: no broker positions, ORDERS=0
            "activity_feed": feed,
            "supervisor": {"read_only": True, "ORDERS": 0},
        }

    @staticmethod
    def _build() -> str:
        try:
            return subprocess.check_output(
                ["git", "rev-parse", "--short", "HEAD"], cwd=Path(__file__).resolve().parents[2],
                text=True, stderr=subprocess.DEVNULL).strip()
        except Exception:
            return "local"

    def candles(self, arm: str, tf: str, limit: int) -> dict[str, Any]:
        bars = self._candles(arm, tf, limit)
        return {"symbol": f"FROZEN_V2/{arm}", "tf": tf if tf in TF_SECONDS else "M5",
                "tf_sec": TF_SECONDS.get(tf, 300), "source": "real bid/ask ticks · 1s replay",
                "file": ", ".join("/".join(p.parts[-3:]) for p in self.files[:4]),
                "candles": bars, "pairs": self.arms[arm]["_pairs"],
                "spread": round(bars[-1]["sp"], 3) if bars else 0.0}

    def ticks(self, arm: str, limit: int) -> dict[str, Any]:
        rows = self.rows[-limit:] if limit > 0 else self.rows
        pts = [{"ts": int(ts), "t": int(ts), "time": _hhmm(ts),
                "bid": round(bid, 3), "ask": round(ask, 3), "mid": round((bid + ask) / 2, 3),
                "price": round((bid + ask) / 2, 3)}
               for ts, bid, ask in rows]
        spread = round(rows[-1][2] - rows[-1][1], 3) if rows else 0.0
        return {"symbol": f"FROZEN_V2/{arm}", "points": pts, "spread": spread,
                "file": ", ".join(p.name for p in self.files[:4])}

    def pnl_curve(self, arm: str) -> dict[str, Any]:
        res = self.arms[arm]
        s = res["summary"]
        return {"symbol": f"FROZEN_V2/{arm}", "venue": "READ-ONLY REPLAY",
                "points": res["_points"], "summary": s,
                "config_hash": HASH_V2, "orders": 0}

    def trade_report(self, arm: str, open_ts: int, close_ts: int) -> dict[str, Any]:
        leg = next((leg for leg in self.arms[arm].get("legs", [])
                    if int(leg["entry_ts"]) == open_ts and int(leg["exit_ts"]) == close_ts), None)
        if leg is None:
            return {"ok": False, "error": "leg not found in FROZEN_V2 replay"}
        lo, hi = int(open_ts), int(close_ts)
        win = [r for r in self.rows if lo <= int(r[0]) <= hi]
        entry = float(leg["entry"])
        sign = 1.0 if str(leg["side"]).upper() == "BUY" else -1.0
        mfe = max(sign * (r[1] - entry) / PIP for r in win) if win else 0.0
        mae = min(sign * (r[1] - entry) / PIP for r in win) if win else 0.0
        lines = [
            "FROZEN_V2 · REPORT خروج/ورود لگ (ORDERS=0, replay آفلاین)",
            f"Motor: FROZEN_V2 · Arm {arm} · hash {HASH_V2}",
            f"Entry ts: {leg['entry_ts']} | Side: {leg['side']} | Lot: 0.01 | δ={leg['delta_pips']}p",
            f"Entry: {leg['open_time_utc']} @ {leg['entry']}",
            f"Exit : {leg['close_time_utc']} @ {leg['exit']} ({leg['close_reason']})",
            f"Hold : {leg['hold_min']} min | Net P&L: {leg['net_pnl_usd']} USD",
            f"MFE  : {mfe:.2f} pips | MAE: {mae:.2f} pips | 1s ticks in window: {len(win):,}",
            "--- 1s ticks (ts_utc, bid, ask) ---",
        ]
        step = max(1, len(win) // 400)
        for r in win[::step]:
            lines.append(f"{_hhmm(r[0])}  {r[1]:.3f}  {r[2]:.3f}")
        return {"ok": True, "report": "\n".join(lines),
                "pnl_usd": float(leg["net_pnl_usd"]),
                "reason": leg["close_reason"], "wave_id": leg["entry_ts"],
                "ticks_in_window": len(win), "seconds_with_data": len(win)}

    def motor_params(self) -> dict[str, Any]:
        return {
            "ok": True, "model": "FROZEN_V2 · Arm A/B (GS/A بهینه · پیش‌ثبت‌شده)",
            "config_hash": HASH_V2, "orders": 0, "read_only": True,
            "params": {
                k: v for k, v in FROZEN_V2.items()
                if isinstance(v, (int, float, str, bool))
            } | {"arm_A": "ICDF δ (seed 20250911)", "arm_B": "TP 50p",
                 "lot": 0.01, "commission_usd_per_lot": 20.0,
                 "entry_gate": "Closed-H1 ValidatedF1GateV2 + GS_phase10(thr=1075)",
                 "exit": "Amir LIMIT_ARM (VWAP basket, no SL / no time-stop / no kill)"},
            "arms": {a: {k: v for k, v in self.arms[a]["summary"].items()} for a in ARMS},
            "flags": self.arms[self.default_arm].get("flags", []),
            "data": {"files": ["/".join(p.parts[-3:]) for p in self.files[:12]],
                     "quotes": self.tick_count, "ticks_1s": len(self.rows),
                     "range_utc": self.arms[self.default_arm]["range_utc"]},
        }

    def ledger(self, arm: str) -> dict[str, Any]:
        res = self.arms[arm]
        events = []
        for b in res.get("baskets", []):
            events.append({"ts_utc": _utc(b["close_ts"]), "type": "BASKET",
                           "arm": arm, "symbol": f"FROZEN_V2/{arm}",
                           "detail": f"#{b['basket_id']} {b['direction']} · {b['n_legs']} legs · δ={b['delta_pips']}p · {b['close_reason']}",
                           "pnl_usd": b["net_pnl_usd"]})
        for leg in res.get("legs", [])[:200]:
            events.append({"ts_utc": leg["close_time_utc"], "type": "LEG",
                           "arm": arm, "symbol": f"FROZEN_V2/{arm}",
                           "detail": f"{leg['side']} {leg['entry']}→{leg['exit']} · {leg['close_reason']} · {leg['delta_pips']}p",
                           "pnl_usd": leg["net_pnl_usd"]})
        events.sort(key=lambda e: str(e["ts_utc"]), reverse=True)
        days = sorted({str(e["ts_utc"])[:10] for e in events}, reverse=True)
        return {"ok": True, "arm": arm, "days": days, "events": events[:600],
                "summary": res["summary"], "close_reasons": res["close_reasons"],
                "gate_reasons": res["gate_reasons"], "flags": res["flags"]}

    def engine_log(self, arm: str, limit: int = 2000) -> dict[str, Any]:
        res = self.arms[arm]
        s = res["summary"]
        lines = [
            f"FROZEN_V2 read-only replay · Arm {arm} · config_hash {HASH_V2} · ORDERS=0",
            f"data: {self.tick_count:,} real quotes from {len(self.files)} file(s) → {len(self.rows):,} 1s ticks",
            f"range_utc: {res['range_utc'][0]} .. {res['range_utc'][1]}",
            f"verdict: {res['verdict']} | flags: {', '.join(res['flags']) or 'none'}",
            f"summary: {s['n_baskets']} baskets / {s['n_legs']} legs | net {s['net_usd']} USD | "
            f"PF legs {s['pf_legs']} | PF baskets {s['pf_baskets']} | WR {s['wr_leg_pct']}% | "
            f"MaxDD {s['maxdd_closed']} USD | worst float {s['worst_floating_open']} USD",
            f"close_reasons: {res['close_reasons']} | gate_reasons: {res['gate_reasons']}",
            "governance: read-only replay, no broker connection, no orders, FROZEN_V2 immutable",
        ]
        for b in res.get("baskets", []):
            lines.append(f"{_utc(b['close_ts'])} BASKET #{b['basket_id']} {b['direction']} "
                         f"{b['n_legs']} legs δ={b['delta_pips']}p {b['close_reason']} "
                         f"net={b['net_pnl_usd']:+.2f} equity={b['equity']:+.2f}")
        return {"ok": True, "arm": arm, "lines": lines[-limit:], "code": 0,
                "ea": "NOT_CONNECTED (ORDERS=0)", "raw": "\n".join(lines[-limit:])}

    def report(self, arm: str) -> dict[str, Any]:
        res = self.arms[arm]
        s = res["summary"]
        monthly = "\n".join(
            f"  {m['month']}: {m['n_baskets']} baskets / {m['n_legs']} legs | "
            f"net {m['net_usd']:+.2f} USD | PF {m['pf_legs']}"
            for m in res["monthly"])
        both = "\n".join(
            f"  Arm {a}: {self.arms[a]['summary']['n_baskets']} baskets / "
            f"{self.arms[a]['summary']['n_legs']} legs | net {self.arms[a]['summary']['net_usd']:+.2f} USD | "
            f"PF {self.arms[a]['summary']['pf_legs']}"
            for a in ARMS)
        text = (
            "FROZEN_V2 STUDIO · READ-ONLY · ORDERS=0\n"
            f"config_hash: {HASH_V2}\n"
            f"data: {self.tick_count:,} real quotes / {len(self.files)} file(s) → {len(self.rows):,} 1s ticks\n"
            f"range_utc: {res['range_utc'][0]} .. {res['range_utc'][1]}\n"
            f"active arm: {arm} | verdict: {res['verdict']}\n\n"
            f"Arm {arm}: {s['n_baskets']} baskets / {s['n_legs']} legs | net {s['net_usd']:+.2f} USD | "
            f"PF legs {s['pf_legs']} | WR {s['wr_leg_pct']}% | MaxDD {s['maxdd_closed']} USD | "
            f"worst float {s['worst_floating_open']} USD\n"
            f"Both arms:\n{both}\n\nMonthly (Arm {arm}):\n{monthly}\n\n"
            f"close_reasons: {res['close_reasons']}\nflags: {res['flags']}\n"
            "Read-only replay · no broker · no orders · only FROZEN_V2.\n"
        )
        return {"ok": True, "text": text}

    def offline_symbols(self) -> dict[str, Any]:
        return {"ok": True, "symbols": list(self.archive_sources),
                "ranges": {k: [v[0]["t"], v[-1]["t"]] for k, v in self.archive_sources.items()}}

    def offline_ticks(self, source: str, start: int | None, end: int | None) -> dict[str, Any]:
        bars = self.archive_sources.get(source)
        if not bars:
            return {"ok": False, "error": f"unknown archive source {source!r}"}
        if start is not None:
            bars = [b for b in bars if b["t"] >= start]
        if end is not None:
            bars = [b for b in bars if b["t"] <= end]
        return {"ok": True, "source": source, "symbol": f"FROZEN_V2/{self.default_arm}",
                "candles": bars[-2000:], "count": len(bars)}

    def clocks(self) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        tehran = now + timedelta(hours=3, minutes=30)
        return {"ok": True, "utc": now.isoformat(), "tehran": tehran.isoformat(),
                "data_start_utc": self.arms[self.default_arm]["range_utc"][0],
                "data_end_utc": self.arms[self.default_arm]["range_utc"][-1],
                "broker": "NOT_CONNECTED (ORDERS=0)", "ea": "NOT_CONNECTED"}


def make_handler(studio: FrozenV2Studio) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _json(self, code: int, obj: Any) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _html(self) -> None:
            body = WEB.read_bytes() if WEB.is_file() else b"studio.html missing"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _dispatch(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            q = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
            arm = (q.get("arm") or studio.default_arm).upper()
            if arm not in ARMS:
                arm = studio.default_arm
            try:
                if path == "/" or path == "/studio.html":
                    return self._html()
                if path == "/api/state":
                    return self._json(200, studio.state(arm))
                if path == "/api/candles":
                    return self._json(200, studio.candles(arm, q.get("tf", "M5"), int(q.get("limit", 600))))
                if path == "/api/ticks":
                    return self._json(200, studio.ticks(arm, int(q.get("limit", 900))))
                if path == "/api/pnl_curve":
                    return self._json(200, studio.pnl_curve(arm))
                if path == "/api/trade-report":
                    return self._json(200, studio.trade_report(
                        arm, int(q.get("open_ts", 0)), int(q.get("close_ts", 0))))
                if path == "/api/motor":
                    return self._json(200, studio.motor_params())
                if path == "/api/ledger":
                    return self._json(200, studio.ledger(arm))
                if path == "/api/engine-log":
                    return self._json(200, studio.engine_log(arm, int(q.get("limit", 2000))))
                if path == "/api/report":
                    return self._json(200, studio.report(arm))
                if path == "/api/offline_symbols":
                    return self._json(200, studio.offline_symbols())
                if path == "/api/offline_ticks":
                    return self._json(200, studio.offline_ticks(
                        q.get("source", ""),
                        int(q["from"]) if q.get("from") else None,
                        int(q["to"]) if q.get("to") else None))
                if path == "/api/clocks":
                    return self._json(200, studio.clocks())
                if path == "/api/autostart":
                    return self._json(200, {"ok": True, "enabled": False,
                                            "reason": "read-only FROZEN_V2 replay · ORDERS=0"})
                if path == "/api/control":
                    return self._json(403, {"ok": False,
                                            "error": "read-only studio · no orders, no broker connection"})
                return self._json(404, {"ok": False, "error": "not found"})
            except Exception as exc:
                return self._json(500, {"ok": False, "error": str(exc)})

        def do_GET(self) -> None:
            self._dispatch()

        def do_POST(self) -> None:
            self._dispatch()

    return Handler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="FROZEN_V2 read-only Studio (ORDERS=0)")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--tick-dir", dest="tick_dirs", action="append", type=Path, default=[])
    parser.add_argument("--symbol", default="all")
    parser.add_argument("--max-ticks", type=int, default=MAX_LOCAL_TICKS)
    parser.add_argument("--arm", default="A", choices=list(ARMS))
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[2]
    studio = FrozenV2Studio(root=root, tick_dirs=args.tick_dirs, max_ticks=args.max_ticks,
                            symbol=args.symbol, arm=args.arm)
    if studio.load_error:
        print(f"[FROZEN_V2 STUDIO] {studio.load_error}", flush=True)
    else:
        print(f"FROZEN_V2 Studio · read-only · ORDERS=0 · http://{args.host}:{args.port}", flush=True)
        print(f"Loaded {studio.tick_count:,} real quotes from {len(studio.files)} file(s); "
              f"{len(studio.rows):,} 1s ticks", flush=True)
    httpd = ThreadingHTTPServer((args.host, args.port), make_handler(studio))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
