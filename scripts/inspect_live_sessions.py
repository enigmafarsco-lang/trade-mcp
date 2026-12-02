#!/usr/bin/env python3
"""Inspect live paper windows, trade logs, and second-by-second tick chart timeline (read-only, ORDERS=0).

Produces a compact human-readable audit of:
  1. All live JSON snapshots in reports/paper_live/*.json
  2. All recorded trade/wave/alert logs in logs/*.jsonl
  3. Exact 15-minute OHLC + volatility + >=$5 swing timeline rebuilt from logs/s1_ticks_*.jsonl

Optionally writes a compact (<30 KB) git-safe JSON summary to reports/paper_live/live_audit_summary.json.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp.all_weather_paper import AllWeatherPaperSuite  # noqa: E402
from trade_mcp.s1_impulse_audit import load_tick_stream, run_structural_benchmark  # noqa: E402


def _iso_hms(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _hm(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%H:%M")


def _read_jsonl_rows(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.exists():
        return rows
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                rows.append(obj)
    return rows


def summarize_tick_chart(path: Path) -> dict[str, Any]:
    """Build 15-minute chart buckets + >=$5 swing catalog directly from raw tick-by-second JSONL."""
    ticks = load_tick_stream(path, rebuild_m1=False)
    if not ticks:
        return {"file": path.name, "ticks": 0, "buckets_15m": [], "swings_5usd": []}

    t0 = ticks[0][0]
    t1 = ticks[-1][0]
    dur_min = round((t1 - t0) / 60.0, 1)

    mids: list[float] = []
    spreads: list[float] = []
    sec_hist: deque[tuple[int, float]] = deque(maxlen=400)
    cur_sec: tuple[int, float] | None = None

    # 15-minute chart buckets + 1-minute ATR tracker
    buckets: dict[int, dict[str, Any]] = {}
    m1_bars: dict[int, list[float]] = {}  # bar_id -> [h, l]
    max_abs_60s_all = 0.0
    swings: list[dict[str, Any]] = []
    last_swing_end_ts = 0.0

    # Track 5-minute rolling extremes for >=$5 swings
    win_5m: deque[tuple[float, float]] = deque()

    for ts, bid, ask, _ in ticks:
        mid = 0.5 * (bid + ask)
        sp = ask - bid
        mids.append(mid)
        spreads.append(sp)
        sec = int(ts)

        if cur_sec is None:
            cur_sec = (sec, mid)
        elif sec > cur_sec[0]:
            sec_hist.append(cur_sec)
            while sec_hist and (sec - sec_hist[0][0]) > 320:
                sec_hist.popleft()
            cur_sec = (sec, mid)
        else:
            cur_sec = (sec, mid)

        # Causal 60s move
        m60 = 0.0
        t_cut60 = sec - 60
        for s_ts, s_mid in sec_hist:
            if s_ts >= t_cut60:
                m60 = mid - s_mid
                break
        if abs(m60) > max_abs_60s_all:
            max_abs_60s_all = abs(m60)

        # 1m bar H/L
        m1_id = int(ts // 60)
        if m1_id not in m1_bars:
            m1_bars[m1_id] = [mid, mid]
        else:
            if mid > m1_bars[m1_id][0]:
                m1_bars[m1_id][0] = mid
            if mid < m1_bars[m1_id][1]:
                m1_bars[m1_id][1] = mid

        # 15m bucket
        b15 = int(ts // 900) * 900
        if b15 not in buckets:
            buckets[b15] = {
                "start_ts": b15,
                "start_hm": _hm(b15),
                "o": mid,
                "h": mid,
                "l": mid,
                "c": mid,
                "ticks": 1,
                "max_60s": abs(m60),
                "sp_sum": sp,
                "m1_ids": {m1_id},
            }
        else:
            bk = buckets[b15]
            bk["h"] = max(bk["h"], mid)
            bk["l"] = min(bk["l"], mid)
            bk["c"] = mid
            bk["ticks"] += 1
            bk["max_60s"] = max(bk["max_60s"], abs(m60))
            bk["sp_sum"] += sp
            bk["m1_ids"].add(m1_id)

        # 5m swing detector (non-overlapping >=$5 moves within 5 minutes)
        win_5m.append((ts, mid))
        while win_5m and (ts - win_5m[0][0]) > 300.0:
            win_5m.popleft()
        if ts - last_swing_end_ts >= 180.0 and len(win_5m) >= 20:
            lo_ts, lo_px = min(win_5m, key=lambda x: x[1])
            hi_ts, hi_px = max(win_5m, key=lambda x: x[1])
            if (mid - lo_px) >= 5.0 and (ts - lo_ts) >= 15.0:
                swings.append({
                    "time": _iso_hms(lo_ts)[11:19],
                    "side": "BUY",
                    "move_usd": round(mid - lo_px, 2),
                    "dur_sec": int(ts - lo_ts),
                    "from_px": round(lo_px, 2),
                    "to_px": round(mid, 2),
                    "m60": round(m60, 2),
                })
                last_swing_end_ts = ts
            elif (hi_px - mid) >= 5.0 and (ts - hi_ts) >= 15.0:
                swings.append({
                    "time": _iso_hms(hi_ts)[11:19],
                    "side": "SELL",
                    "move_usd": round(hi_px - mid, 2),
                    "dur_sec": int(ts - hi_ts),
                    "from_px": round(hi_px, 2),
                    "to_px": round(mid, 2),
                    "m60": round(m60, 2),
                })
                last_swing_end_ts = ts

    bucket_rows: list[dict[str, Any]] = []
    for b15 in sorted(buckets.keys()):
        bk = buckets[b15]
        m1_ranges = [m1_bars[i][0] - m1_bars[i][1] for i in bk["m1_ids"] if i in m1_bars]
        avg_m1_rng = round(sum(m1_ranges) / len(m1_ranges), 2) if m1_ranges else 0.0
        bucket_rows.append({
            "hm": bk["start_hm"],
            "o": round(bk["o"], 2),
            "h": round(bk["h"], 2),
            "l": round(bk["l"], 2),
            "c": round(bk["c"], 2),
            "delta": round(bk["c"] - bk["o"], 2),
            "range": round(bk["h"] - bk["l"], 2),
            "max_60s": round(bk["max_60s"], 2),
            "avg_m1_rng": avg_m1_rng,
            "avg_sp": round(bk["sp_sum"] / max(1, bk["ticks"]), 2),
            "ticks": bk["ticks"],
        })

    return {
        "file": path.name,
        "ticks": len(ticks),
        "start_srv": _iso_hms(t0),
        "end_srv": _iso_hms(t1),
        "duration_min": dur_min,
        "low": round(min(mids), 2),
        "high": round(max(mids), 2),
        "range": round(max(mids) - min(mids), 2),
        "avg_spread": round(sum(spreads) / len(spreads), 3),
        "max_spread": round(max(spreads), 3),
        "max_abs_60s": round(max_abs_60s_all, 2),
        "buckets_15m": bucket_rows,
        "swings_5usd": swings,
    }


def summarize_live_reports(reports_dir: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not reports_dir.exists():
        return out
    for p in sorted(reports_dir.glob("*.json")):
        if p.name == "live_audit_summary.json":
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        schema = str(data.get("schema", "unknown"))
        live_st = data.get("live_state", {}) if isinstance(data.get("live_state"), dict) else {}
        row: dict[str, Any] = {
            "file": p.name,
            "schema": schema,
            "status": data.get("status"),
            "orders_submitted": data.get("orders_submitted"),
            "started_utc": data.get("started_utc"),
            "updated_utc": data.get("updated_utc"),
            "elapsed_min": data.get("elapsed_minutes"),
            "ticks": live_st.get("ticks_processed", data.get("ticks_processed")),
            "reconnects": live_st.get("reconnect_count", data.get("reconnect_count")),
            "errors": live_st.get("consecutive_errors", data.get("consecutive_errors")),
        }
        if "account" in data and isinstance(data["account"], dict):
            a = data["account"]
            row["profit_usd"] = a.get("net_profit_usd")
            row["trades"] = a.get("trades_count")
            row["wl"] = f"{a.get('wins', 0)}/{a.get('losses', 0)}"
            row["max_dd"] = a.get("max_dd_usd")
            row["open_count"] = a.get("open_positions_count")
        elif "demo_account" in data and isinstance(data["demo_account"], dict):
            da = data["demo_account"]
            sh = data.get("strategy_shadow") or {}
            row["profit_usd"] = da.get("session_pnl_usd")
            row["trades"] = sh.get("trades_count", data.get("orders_filled"))
            row["wl"] = f"{sh.get('wins', 0)}/{sh.get('losses', 0)}"
            row["max_dd"] = 0.0
            row["open_count"] = len(data.get("open_tickets") or [])
        elif "proven_portfolio" in data and isinstance(data["proven_portfolio"], dict):
            pp = data["proven_portfolio"]
            row["profit_usd"] = pp.get("realized_pnl_usd")
            row["trades"] = pp.get("trades_count")
            row["wl"] = f"{pp.get('wins', 0)}/{pp.get('losses', 0)}"
            row["max_dd"] = pp.get("sum_symbol_max_dd_usd")
            row["open_count"] = pp.get("open_positions_count")
            sym_map = data.get("symbols", {})
            if isinstance(sym_map, dict):
                row["engines"] = {
                    f"{sym}({sdata.get('role', 'proven')[:1].upper()})": {
                        "waves": (sdata.get("account") or {}).get("trades_count", 0),
                        "wl": f"{(sdata.get('account') or {}).get('wins', 0)}/{(sdata.get('account') or {}).get('losses', 0)}",
                        "pnl": (sdata.get("account") or {}).get("net_profit_usd", 0.0),
                    }
                    for sym, sdata in sym_map.items()
                    if isinstance(sdata, dict)
                }
        elif "engines" in data and isinstance(data["engines"], dict):
            eng_brief: dict[str, Any] = {}
            for k, v in data["engines"].items():
                if isinstance(v, dict):
                    eng_brief[k] = {
                        "waves": v.get("waves_count", 0),
                        "wl": f"{v.get('wins', 0)}/{v.get('losses', 0)}",
                        "pnl": v.get("realized_pnl_usd", 0.0),
                    }
            row["engines"] = eng_brief
            if "combined_dynamic" in data and isinstance(data["combined_dynamic"], dict):
                row["combined_dynamic"] = {
                    "waves": data["combined_dynamic"].get("waves_count", 0),
                    "net": data["combined_dynamic"].get("net_usd", 0.0),
                }
        elif "summary" in data and isinstance(data["summary"], dict):
            s = data["summary"]
            row["profit_usd"] = s.get("net_pnl_usd", s.get("realized_pnl_usd"))
            row["trades"] = s.get("closed_trades_count", s.get("trades", s.get("waves_count")))
            row["wl"] = f"{s.get('wins', 0)}/{s.get('losses', 0)}"
            row["max_dd"] = s.get("max_dd_usd", s.get("max_dd_pct"))
            if "by_engine" in s and isinstance(s["by_engine"], dict):
                row["engines"] = {
                    k: {
                        "waves": v.get("trades", 0),
                        "wl": f"{v.get('wins', 0)}/{v.get('losses', 0)}",
                        "pnl": v.get("net_usd", 0.0),
                    }
                    for k, v in s["by_engine"].items()
                    if isinstance(v, dict)
                }
        out.append(row)
    return out


def summarize_log_snapshots(logs_dir: Path) -> list[dict[str, Any]]:
    """Read local logs/*.json snapshots (e.g. champions_paper_state.json, tick_accel_paper.json) for git-safe summary."""
    out: list[dict[str, Any]] = []
    if not logs_dir.exists():
        return out
    champ_p = logs_dir / "champions_paper_state.json"
    if champ_p.exists():
        try:
            d = json.loads(champ_p.read_text(encoding="utf-8"))
            closed = d.get("closed_trades", []) if isinstance(d, dict) else []
            pnls = [float(t.get("pnl_usd", t.get("net_pnl_usd", 0.0))) for t in closed if isinstance(t, dict)]
            out.append({
                "file": champ_p.name,
                "schema": "champions_paper_state",
                "realized_pnl_usd": round(float(d.get("realized_pnl_usd", sum(pnls))), 2),
                "trades": len(closed),
                "wins": sum(1 for x in pnls if x > 0),
                "losses": sum(1 for x in pnls if x <= 0),
                "open_positions": len(d.get("positions", {})) if isinstance(d.get("positions"), dict) else 0,
                "last_trades": closed[-10:],
            })
        except Exception:
            pass
    tick_p = logs_dir / "tick_accel_paper.json"
    if tick_p.exists():
        try:
            d = json.loads(tick_p.read_text(encoding="utf-8"))
            s = d.get("summary", {}) if isinstance(d, dict) else {}
            out.append({
                "file": tick_p.name,
                "schema": "tick_accel_paper",
                "recorded_at_utc": d.get("recorded_at_utc"),
                "samples_count": d.get("samples_count"),
                "realized_pnl_usd": s.get("net_pnl_usd"),
                "trades": s.get("trades"),
                "wins": s.get("wins"),
                "losses": s.get("losses"),
                "max_dd_usd": s.get("max_dd_usd"),
                "last_trades": (d.get("trades") or [])[-10:],
            })
        except Exception:
            pass
    return out


def summarize_trade_logs(logs_dir: Path) -> list[dict[str, Any]]:
    names: list[str] = []
    if logs_dir.exists():
        names.extend(sorted(p.name for p in logs_dir.glob("all_weather_paper_trades*.jsonl")))
    for fixed in (
        "champions_paper_trades.jsonl",
        "s1_dual_radar_waves.jsonl",
        "s1_velocity_paper_waves.jsonl",
        "shock_radar_alerts.jsonl",
    ):
        if fixed not in names:
            names.append(fixed)
    out: list[dict[str, Any]] = []
    for name in names:
        p = logs_dir / name
        if not p.exists():
            continue
        rows = _read_jsonl_rows(p)
        pnls = [
            float(r["net_pnl_usd"] if "net_pnl_usd" in r else r["pnl_usd"])
            for r in rows
            if ("net_pnl_usd" in r or "pnl_usd" in r)
        ]
        out.append({
            "file": name,
            "count": len(rows),
            "net_pnl_usd": round(sum(pnls), 2) if pnls else None,
            "wins": sum(1 for x in pnls if x > 0) if pnls else None,
            "losses": sum(1 for x in pnls if x <= 0) if pnls else None,
            "last_rows": rows[-10:],
        })
    return out


def inspect_recent_spike(path: Path, *, last_minutes: float = 240.0) -> dict[str, Any]:
    """Full 4-hour causal trade audit + 1m bars (last 30m) + 10s tape around the biggest spike."""
    ticks = load_tick_stream(path, rebuild_m1=True)
    if not ticks:
        return {"file": path.name, "minutes": [], "tape_10s": [], "aw_trades": [], "all_28_trades": []}

    t_end = ticks[-1][0]
    t_cut = t_end - max(1.0, last_minutes) * 60.0
    t_min_bar_cut = t_end - min(max(15.0, last_minutes), 30.0) * 60.0

    # 1) Build 1m bars (last 30m) + 10s tape (last 60m, later trimmed to ±4m around peak spike)
    sec_hist: deque[tuple[int, float]] = deque(maxlen=400)
    cur_sec: tuple[int, float] | None = None
    m1_map: dict[int, dict[str, Any]] = {}
    s10_map: dict[int, dict[str, Any]] = {}
    peak_spike_ts = t_end
    peak_spike_abs_m60 = -1.0

    for ts, bid, ask, _ in ticks:
        mid = 0.5 * (bid + ask)
        sp = ask - bid
        sec = int(ts)
        if cur_sec is None:
            cur_sec = (sec, mid)
        elif sec > cur_sec[0]:
            sec_hist.append(cur_sec)
            while sec_hist and (sec - sec_hist[0][0]) > 120:
                sec_hist.popleft()
            cur_sec = (sec, mid)
        else:
            cur_sec = (sec, mid)

        if ts < t_end - 3600.0:
            continue

        # Causal 10s & 60s move + 60s efficiency
        m10 = 0.0
        for s_ts, s_mid in sec_hist:
            if s_ts >= sec - 10:
                m10 = mid - s_mid
                break
        m60 = 0.0
        path60 = 0.0
        prev_m: float | None = None
        for s_ts, s_mid in sec_hist:
            if s_ts >= sec - 60:
                if prev_m is None:
                    m60 = mid - s_mid
                else:
                    path60 += abs(s_mid - prev_m)
                prev_m = s_mid
        if prev_m is not None:
            path60 += abs(mid - prev_m)
        eff60 = (abs(m60) / path60) if path60 > 1e-9 else 0.0

        if abs(m60) > peak_spike_abs_m60:
            peak_spike_abs_m60 = abs(m60)
            peak_spike_ts = ts

        if ts >= t_min_bar_cut:
            b1 = int(ts // 60) * 60
            if b1 not in m1_map:
                m1_map[b1] = {
                    "hm": _hm(b1),
                    "o": mid,
                    "h": mid,
                    "l": mid,
                    "c": mid,
                    "max_10s": m10,
                    "max_60s": m60,
                    "peak_eff60": eff60,
                    "max_sp": sp,
                }
            else:
                bm = m1_map[b1]
                bm["h"] = max(bm["h"], mid)
                bm["l"] = min(bm["l"], mid)
                bm["c"] = mid
                if abs(m10) > abs(bm["max_10s"]):
                    bm["max_10s"] = m10
                if abs(m60) > abs(bm["max_60s"]):
                    bm["max_60s"] = m60
                    bm["peak_eff60"] = eff60
                bm["max_sp"] = max(bm["max_sp"], sp)

        b10 = int(ts // 10) * 10
        if b10 not in s10_map:
            s10_map[b10] = {
                "hms": _iso_hms(b10)[11:19],
                "o": mid,
                "h": mid,
                "l": mid,
                "c": mid,
                "m60": m60,
                "eff60": eff60,
                "sp": sp,
            }
        else:
            bs = s10_map[b10]
            bs["h"] = max(bs["h"], mid)
            bs["l"] = min(bs["l"], mid)
            bs["c"] = mid
            if abs(m60) > abs(bs["m60"]):
                bs["m60"] = m60
                bs["eff60"] = eff60
            bs["sp"] = max(bs["sp"], sp)

    minutes_rows = [
        {
            "hm": v["hm"],
            "o": round(v["o"], 2),
            "h": round(v["h"], 2),
            "l": round(v["l"], 2),
            "c": round(v["c"], 2),
            "delta": round(v["c"] - v["o"], 2),
            "range": round(v["h"] - v["l"], 2),
            "max_10s": round(v["max_10s"], 2),
            "max_60s": round(v["max_60s"], 2),
            "eff60": round(v["peak_eff60"], 2),
            "max_sp": round(v["max_sp"], 2),
        }
        for _, v in sorted(m1_map.items())
    ]
    # Center 10s tape ±4 minutes around the biggest |60s| spike in the last 60 minutes
    tape_10s = [
        {
            "hms": v["hms"],
            "o": round(v["o"], 2),
            "h": round(v["h"], 2),
            "l": round(v["l"], 2),
            "c": round(v["c"], 2),
            "delta": round(v["c"] - v["o"], 2),
            "m60": round(v["m60"], 2),
            "eff60": round(v["eff60"], 2),
            "sp": round(v["sp"], 2),
        }
        for b10, v in sorted(s10_map.items())
        if (peak_spike_ts - 240.0) <= b10 <= (peak_spike_ts + 240.0)
    ]

    # 2) Replay FULL file causally through AllWeatherPaperSuite + all 28 benchmark strategies,
    #    then filter trades that overlapped the last N minutes!
    suite = AllWeatherPaperSuite(initial_capital_usd=1000.0)
    for ts, bid, ask, m1_ctx in ticks:
        suite.on_tick(ts=ts, bid=bid, ask=ask, m1_context=m1_ctx)
    suite.close_all_open(ts=ticks[-1][0], bid=ticks[-1][1], ask=ticks[-1][2], reason="eof_now")
    aw_recent = [
        {
            "engine": t.get("engine_label", t.get("engine")),
            "opened": str(t.get("opened_utc", ""))[11:19],
            "closed": str(t.get("closed_utc", ""))[11:19],
            "side": str(t.get("side", "")).upper(),
            "lot": t.get("total_volume"),
            "entry": t.get("avg_entry"),
            "exit": t.get("exit_price"),
            "pnl": t.get("net_pnl_usd"),
            "reason": t.get("exit_reason"),
        }
        for t in suite.trades_closed
        if float(t.get("closed_at", 0.0)) >= t_cut or float(t.get("opened_at", 0.0)) >= t_cut
    ]

    bench_rows = run_structural_benchmark(ticks)
    active_28: list[dict[str, Any]] = []
    for r in bench_rows:
        recent_w = [
            w for w in r["waves"] if float(w.get("closed_at", 0.0)) >= t_cut or float(w.get("opened_at", 0.0)) >= t_cut
        ]
        if recent_w:
            active_28.append({
                "strategy": r["strategy"],
                "trades": len(recent_w),
                "net_usd": round(sum(float(w["net_pnl_usd"]) for w in recent_w), 2),
                "waves": [
                    {
                        "opened": str(w.get("opened_utc", ""))[11:19],
                        "closed": str(w.get("closed_utc", ""))[11:19],
                        "side": str(w.get("side", "")).upper(),
                        "lot": w.get("total_volume"),
                        "entry": w.get("avg_entry"),
                        "exit": w.get("exit_price"),
                        "pnl": w.get("net_pnl_usd"),
                        "reason": w.get("exit_reason"),
                    }
                    for w in recent_w
                ],
            })

    return {
        "file": path.name,
        "window_start_srv": _iso_hms(t_cut),
        "window_end_srv": _iso_hms(t_end),
        "last_minutes": last_minutes,
        "peak_spike_srv": _iso_hms(peak_spike_ts),
        "peak_spike_abs_m60": round(peak_spike_abs_m60, 2),
        "minutes": minutes_rows,
        "tape_10s": tape_10s,
        "aw_status_at_end": suite.live_status(t_end),
        "aw_trades": aw_recent,
        "all_28_trades": active_28,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit live paper windows & tick-by-second chart timeline (ORDERS=0)")
    parser.add_argument("--tick-files", nargs="*", default=[], help="Specific tick JSONL files (default: latest 3)")
    parser.add_argument("--latest-ticks", type=int, default=3, help="How many latest tick files to chart (default 3)")
    parser.add_argument("--last-minutes", type=float, default=240.0, help="Causal audit window in minutes (default 240 = 4 hours)")
    parser.add_argument("--save", action="store_true", help="Write compact git-safe JSON to reports/paper_live/live_audit_summary.json")
    args = parser.parse_args(argv)

    os.environ["TRADE_MCP_ALLOW_TRADING"] = "false"
    os.environ["TRADE_MCP_PAPER_TRADING"] = "true"

    reports_dir = ROOT / "reports" / "paper_live"
    logs_dir = ROOT / "logs"

    rep_rows = summarize_live_reports(reports_dir)
    log_snaps = summarize_log_snapshots(logs_dir)
    log_rows = summarize_trade_logs(logs_dir)

    if args.tick_files:
        tick_paths = [Path(x) if Path(x).is_absolute() else (ROOT / x) for x in args.tick_files]
    else:
        gold_ticks = sorted(logs_dir.glob("s1_ticks_XAUUSD*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
        all_ticks = gold_ticks or sorted(logs_dir.glob("s1_ticks_*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
        tick_paths = list(reversed(all_ticks[: max(1, args.latest_ticks)]))

    other_sym_files = sorted(
        (p for p in logs_dir.glob("s1_ticks_*.jsonl") if "XAUUSD" not in p.name.upper()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )[:12]
    other_sym_summaries: list[dict[str, Any]] = []
    for p in other_sym_files:
        tks = load_tick_stream(p, rebuild_m1=False)
        if not tks:
            continue
        mids = [0.5 * (b + a) for _, b, a, _ in tks]
        sps = [a - b for _, b, a, _ in tks]
        avg_sp = sum(sps) / len(sps)
        rng = max(mids) - min(mids)
        other_sym_summaries.append({
            "file": p.name,
            "ticks": len(tks),
            "start_srv": _iso_hms(tks[0][0]),
            "end_srv": _iso_hms(tks[-1][0]),
            "duration_min": round((tks[-1][0] - tks[0][0]) / 60.0, 1),
            "low": round(min(mids), 4),
            "high": round(max(mids), 4),
            "range": round(rng, 4),
            "avg_spread": round(avg_sp, 5),
            "range_to_spread": round(rng / avg_sp, 2) if avg_sp > 1e-9 else 0.0,
        })

    tick_charts = [summarize_tick_chart(p) for p in tick_paths if p.exists()]

    print("=== 1) LIVE PAPER WINDOWS (reports/paper_live/*.json) ===")
    if not rep_rows:
        print("  (No JSON report files found in reports/paper_live/)")
    for r in rep_rows:
        print(
            f"  • {r['file']} | schema={r['schema']} | status={r['status']} | "
            f"start={r['started_utc']} -> upd={r['updated_utc']} ({r['elapsed_min']}m) | "
            f"ticks={r['ticks']} err={r['errors']} rec={r['reconnects']} | ORDERS={r['orders_submitted']}"
        )
        if "profit_usd" in r:
            print(
                f"      Profit=${float(r['profit_usd'] or 0):+.2f} | Trades={r['trades']} ({r['wl']}) | MaxDD=${r['max_dd']}"
            )
        if "engines" in r:
            brief = " | ".join(
                f"{k}:{v['wl']}(${float(v['pnl']):+.2f})" for k, v in r["engines"].items()
            )
            print(f"      Engines: {brief}")

    print("\n=== 2) RECORDED TRADE & ALERT LOGS (logs/*.jsonl + logs/*.json) ===")
    for ls in log_snaps:
        print(
            f"  • {ls['file']} ({ls['schema']}): trades={ls.get('trades')} "
            f"({ls.get('wins')}W/{ls.get('losses')}L) | NET=${float(ls.get('realized_pnl_usd') or 0):+.2f}"
        )
    if not log_rows and not log_snaps:
        print("  (No trade/alert JSONL files found in logs/)")
    for lr in log_rows:
        if lr["net_pnl_usd"] is not None:
            print(f"  • {lr['file']}: {lr['count']} rows | {lr['wins']}W/{lr['losses']}L | NET=${lr['net_pnl_usd']:+.2f}")
        else:
            print(f"  • {lr['file']}: {lr['count']} alerts")
        for row in lr["last_rows"][-5:]:
            t_s = str(row.get("closed_utc") or row.get("exit_utc") or row.get("server_time") or "")[11:19]
            if "net_pnl_usd" in row or "pnl_usd" in row:
                pnl_val = float(row.get("net_pnl_usd", row.get("pnl_usd", 0.0)))
                vol_val = float(row.get("total_volume", row.get("lot", 0.0)))
                ent_val = float(row.get("avg_entry", row.get("entry", 0.0)))
                ex_val = float(row.get("exit_price", row.get("exit", 0.0)))
                eng = row.get("engine_label") or row.get("engine") or row.get("regime") or ""
                print(
                    f"      {t_s} [{eng}] {str(row.get('side', '')).upper():4s} "
                    f"{vol_val:.2f}lot "
                    f"{ent_val:.2f}->{ex_val:.2f} "
                    f"PnL=${pnl_val:+.2f} ({row.get('exit_reason', row.get('reason', ''))})"
                )
            else:
                print(
                    f"      {t_s} [{row.get('tier', '')}] {row.get('side', '')} "
                    f"60s={row.get('move_60s')} eff={row.get('eff_60s')} @ {row.get('bid')}"
                )

    print("\n=== 3) TICK-BY-SECOND CHART TIMELINE (15-MIN BUCKETS + >=$5 SWINGS) ===")
    for tc in tick_charts:
        print(
            f"\n[CHART] {tc['file']} | {tc['start_srv']} -> {tc['end_srv']} ({tc['duration_min']}m, {tc['ticks']} ticks)\n"
            f"        Range: {tc['low']:.2f}..{tc['high']:.2f} (${tc['range']:.2f}) | "
            f"AvgSp=${tc['avg_spread']:.2f} (Max=${tc['max_spread']:.2f}) | Max|60s|=${tc['max_abs_60s']:.2f}"
        )
        print("  TIME  |    OPEN ->   CLOSE (  Δ$  ) |  LOW ..  HIGH  (RNG$ ) | Max60s | M1Rng |  Sp  | Ticks")
        print("  " + "-" * 92)
        for bk in tc["buckets_15m"]:
            print(
                f"  {bk['hm']} | {bk['o']:7.2f} -> {bk['c']:7.2f} ({bk['delta']:+6.2f}) | "
                f"{bk['l']:7.2f}..{bk['h']:7.2f} ({bk['range']:5.2f}) | "
                f"{bk['max_60s']:6.2f} | {bk['avg_m1_rng']:5.2f} | {bk['avg_sp']:4.2f} | {bk['ticks']:5d}"
            )
        if tc["swings_5usd"]:
            print(f"  -- Real >=$5 Swings ({len(tc['swings_5usd'])}) --")
            for sw in tc["swings_5usd"][-15:]:
                print(
                    f"    {sw['time']} {sw['side']:4s} ${sw['move_usd']:+5.2f} in {sw['dur_sec']:3d}s "
                    f"({sw['from_px']:.2f}->{sw['to_px']:.2f}) | m60={sw['m60']:+5.2f}"
                )
        else:
            print("  -- Zero >=$5 swings in 5m window --")

    recent_micro: dict[str, Any] | None = None
    existing_ticks = [p for p in tick_paths if p.exists()]
    if existing_ticks:
        # Prefer the largest continuous file (e.g. full daily recorder) among files updated within 5 min of latest
        max_mtime = max(p.stat().st_mtime for p in existing_ticks)
        fresh = [p for p in existing_ticks if (max_mtime - p.stat().st_mtime) <= 300.0]
        target_path = max(fresh or existing_ticks, key=lambda p: (p.stat().st_size, p.stat().st_mtime))
        recent_micro = inspect_recent_spike(target_path, last_minutes=args.last_minutes)
        print(
            f"\n=== 4) LAST {int(args.last_minutes)} MIN MICROSCOPE ({recent_micro['file']}) ===\n"
            f"Window: {recent_micro['window_start_srv']} -> {recent_micro['window_end_srv']} | "
            f"Peak60s: ${recent_micro['peak_spike_abs_m60']:.2f} @ {recent_micro['peak_spike_srv']}"
        )
        print("  MIN   |    OPEN ->   CLOSE (  Δ$  ) |  LOW ..  HIGH  (RNG$ ) | Max10s | Max60s | Eff60 | MaxSp")
        print("  " + "-" * 94)
        for m in recent_micro["minutes"]:
            print(
                f"  {m['hm']} | {m['o']:7.2f} -> {m['c']:7.2f} ({m['delta']:+6.2f}) | "
                f"{m['l']:7.2f}..{m['h']:7.2f} ({m['range']:5.2f}) | "
                f"{m['max_10s']:+6.2f} | {m['max_60s']:+6.2f} | {m['eff60']:5.2f} | {m['max_sp']:5.2f}"
            )
        print(f"\n  All-Weather (COMBO_AW_PRO_M1) trades in last {int(args.last_minutes)}m: {len(recent_micro['aw_trades'])}")
        for t in recent_micro["aw_trades"]:
            print(
                f"    • [{t['engine']:11s}] {t['opened']}->{t['closed']} {t['side']:4s} {t['lot']:.2f}lot "
                f"{t['entry']:.2f}->{t['exit']:.2f} PnL=${t['pnl']:+.2f} ({t['reason']})"
            )
        print(f"  All-28 strategies that traded in last {int(args.last_minutes)}m: {len(recent_micro['all_28_trades'])}")
        for s in recent_micro["all_28_trades"]:
            print(f"    • {s['strategy']:18s}: {s['trades']} trades | NET=${s['net_usd']:+.2f}")

    if other_sym_summaries:
        print("\n=== 5) OTHER RECORDED SYMBOLS (NON-XAUUSD) ===")
        for osum in other_sym_summaries:
            print(
                f"  • {osum['file']:36s} | {osum['start_srv']} -> {osum['end_srv']} ({osum['duration_min']}m, {osum['ticks']}t) "
                f"| rng={osum['range']:.4g} avgSp={osum['avg_spread']:.4g} ({osum['range_to_spread']:.1f}x)"
            )

    if args.save:
        out_path = reports_dir / "live_audit_summary.json"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema": "live_audit_summary_v1",
            "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "orders_submitted": 0,
            "live_reports": rep_rows,
            "log_snapshots": log_snaps,
            "trade_logs": log_rows,
            "tick_charts": tick_charts,
            "other_symbols": other_sym_summaries,
            "recent_microscope": recent_micro,
        }
        tmp = out_path.with_name(f".{out_path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, out_path)
        print(f"\nSAVED_COMPACT_AUDIT={out_path.relative_to(ROOT)} ({out_path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
