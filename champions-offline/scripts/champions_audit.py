#!/usr/bin/env python3
"""Why did a mother stay shadow-only? What else traded in the last 24 h?

Read-only: it never opens, closes or sends anything. It reads the champion
trader logs (and, when the EA answers, MT5 deal history) and prints:

  * every mother of the window with its session bucket in UTC / Tehran / local,
    the filter that refused it (bad hour, chain cooldown, spread), and whether
    it ever reached the broker;
  * a shift test: the same bad-hour rule applied to log times moved by ±1 h and
    ±2 h. If the verdict flips with a shift, the decision depends on a clock.
    If it does not flip, no clock change would have allowed that trade.
  * a clock check: the measured broker offset (from the EA), the host clock and
    the engine's own UTC stamps, so "was the session/broker clock wrong?" has an
    answer instead of a guess;
  * MT5 deal history for every champion magic, so "was there any other trade?"
    is answered by the broker, not by the log.

Usage (from the repo root):

  .venv/bin/python champions-offline/scripts/champions_audit.py --hours 24
  .venv/bin/python champions-offline/scripts/champions_audit.py --hours 24 --symbol BITCOIN_i
  .venv/bin/python champions-offline/scripts/champions_audit.py --hours 24 --json
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp import broker_clock as bc          # noqa: E402
from trade_mcp import champion_ledger as cl       # noqa: E402

ENGINES = {  # state dir -> (symbol, mother magic, child magic)
    "live_state": ("XAUUSD_i", 770101, 770102),
    "live_state_brent": ("BRN_i", 770201, 770202),
    "live_state_btc": ("BITCOIN_i", 770301, 770302),
    "live_state_eth": ("ETHEREUM_i", 770401, 770402),
}


def tail_lines(path: Path, *, since: datetime) -> list[str]:
    """Log lines newer than ``since`` (stamp parsed from each line, UTC).

    Comparing strings broke as soon as the window crossed midnight; parse the
    ``[YYYY-MM-DDTHH:MM:SSZ]`` stamp instead.
    """
    if not path.is_file():
        return []
    try:
        raw = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    kept: list[str] = []
    for ln in raw:
        stamp = cl._parse_ts(ln[1:21].split("]")[0]) if ln.startswith("[") else None
        if stamp is not None and stamp >= since:
            kept.append(ln)
    return kept


def clocks_agree(files_dir: str, symbol: str = "XAUUSD_i") -> dict:
    """Does the engine's UTC clock match the broker's? Measured, not assumed.

    The engine stamps the log with the host UTC clock and takes bar/tick times
    from the EA. If the host clock were wrong, session buckets and "bad hour"
    decisions would be wrong with it — and nothing in the log would show it.
    This reads the EA's own UTC stamp and the newest M1 bar it serves and
    compares both to the host clock.
    """
    out: dict = {"host_utc": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    try:
        hello = (bc.read_status(files_dir) or {})
    except Exception:                                     # noqa: BLE001
        hello = {}
    ea_epoch = hello.get("utc_epoch")
    if ea_epoch:
        skew = abs(float(now_epoch := out and datetime.now(timezone.utc).timestamp()) - float(ea_epoch))
        out["ea_utc"] = datetime.fromtimestamp(float(ea_epoch), tz=timezone.utc).isoformat(timespec="seconds")
        out["host_vs_ea_seconds"] = round(skew, 1)
        out["agrees"] = skew <= 5
    if files_dir:
        try:
            rows = cl._bridge_request(files_dir, "rates", timeout=8.0, symbol=symbol,
                                      timeframe="M1", count=3) or []
            last = (rows.get("rates") if isinstance(rows, dict) else rows) or []
            if last:
                bar = max(last, key=lambda r: float(r.get("time") or 0))
                bar_ts = float(bar.get("time") or 0)
                now_ts = datetime.now(timezone.utc).timestamp()
                out["last_m1_bar_utc"] = datetime.fromtimestamp(
                    bar_ts, tz=timezone.utc).isoformat(timespec="seconds")
                out["last_bar_age_minutes"] = round((now_ts - bar_ts) / 60.0, 1)
                out["bar_clock_ok"] = abs(now_ts - bar_ts) <= 600
        except Exception as exc:                          # noqa: BLE001
            out["bars_reason"] = str(exc)
    return out


def clock_report(files_dir: str) -> dict:
    ea = bc.probe_ea(files_dir) if files_dir else {}
    now = datetime.now(timezone.utc)
    row = bc.time_row(now.timestamp(), server_offset=ea.get("server_offset_seconds"))
    return {
        "files_dir": files_dir or "",
        "ea_connected": bool(ea.get("ea_connected")),
        "heartbeat_age": ea.get("heartbeat_age_seconds"),
        "server_offset_seconds": ea.get("server_offset_seconds"),
        "server_offset_label": ea.get("server_offset_label"),
        "server_offset_source": ea.get("server_offset_source"),
        "host_clock_matches_ea": ea.get("host_clock_matches_ea"),
        "now_utc": row.get("utc"), "now_tehran": row.get("tehran"),
        "now_srv": row.get("srv"), "reason": ea.get("reason") or "",
    }


def deals_report(files_dir: str, since: datetime) -> dict:
    """MT5 deals for every champion magic in the window (broker truth)."""
    start = int(since.timestamp()) - 7200          # widen, then filter on UTC
    try:
        raw = cl._bridge_request(files_dir, "history_deals", timeout=8.0,
                                 magic=sorted(cl.CHAMPION_MAGICS), start=start) or []
    except Exception as exc:                        # noqa: BLE001 - report, never crash
        return {"status": "unavailable", "reason": str(exc), "rows": []}
    ea = bc.probe_ea(files_dir)
    offset = ea.get("server_offset_seconds")
    rows = []
    for d in raw:
        entry = d.get("entry")
        if str(entry).strip() in ("0", "in", "DEAL_ENTRY_IN"):
            continue                                # entry deals are not round-trips
        server_epoch = float(d.get("time") or 0) + (int(offset) if offset else 0)
        ts = datetime.fromtimestamp(server_epoch, tz=timezone.utc)
        if ts < since:
            continue
        rows.append({"symbol": d.get("symbol"), "ticket": d.get("ticket"),
                     "magic": d.get("magic"),
                     "profit": float(d.get("profit") or 0) + float(d.get("commission") or 0)
                     + float(d.get("swap") or 0),
                     "closed_utc": ts.isoformat(timespec="seconds"),
                     "closed_tehran": ts.astimezone(cl.TEHRAN).isoformat(timespec="seconds")})
    per_symbol: dict[str, dict] = {}
    for r in rows:
        s = per_symbol.setdefault(r["symbol"], {"deals": 0, "net_usd": 0.0})
        s["deals"] += 1
        s["net_usd"] = round(s["net_usd"] + r["profit"], 2)
    return {"status": "verified", "offset_label": cl.offset_label(offset),
            "rows": rows, "per_symbol": per_symbol}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hours", type=float, default=24.0)
    ap.add_argument("--symbol", default="ALL")
    ap.add_argument("--files-dir", default="")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    since = datetime.now(timezone.utc) - timedelta(hours=float(a.hours))
    files_dir = a.files_dir or bc.resolve_files_dir(ROOT) or ""
    print(f"reading {files_dir or 'no MQL5/Files dir'} …", flush=True)
    report: dict = {"since_utc": since.isoformat(timespec="seconds"),
                    "hours": a.hours, "symbol_filter": a.symbol,
                    "clock": clock_report(files_dir),
                    "clocks_agree": clocks_agree(files_dir), "engines": {}}

    for sub, (symbol, mother, child) in ENGINES.items():
        if a.symbol not in ("ALL", symbol):
            continue
        lines = tail_lines(ROOT / "champions-offline" / sub / "trader.log", since=since)
        audit = cl.audit_log_lines(lines, symbol,
                                   shifts_hours=(1, 2, -1, -2))
        state = {}
        sp = ROOT / "champions-offline" / sub / "state.json"
        if sp.is_file():
            try:
                state = json.loads(sp.read_text())
            except Exception:
                state = {}
        report["engines"][symbol] = {
            "state_dir": sub, "magics": [mother, child],
            "log_lines": len(lines), **audit,
            "loss_streak": state.get("loss_streak"), "triggers": state.get("triggers", [])[-5:],
        }
    if files_dir:
        report["deals"] = deals_report(files_dir, since)

    if a.json:
        print(json.dumps(report, ensure_ascii=False, indent=1, default=str))
        return 0

    clk = report["clock"]
    print(f"WINDOW: last {a.hours:g}h (since {report['since_utc']})")
    print(f"CLOCK : UTC {clk['now_utc']} | Tehran {clk['now_tehran']} | "
          f"broker {clk['now_srv']} ({clk['server_offset_label'] or 'UTC?'}) "
          f"from {clk['server_offset_source'] or 'not measured'}")
    if not clk["ea_connected"]:
        print(f"        EA not answering: {clk['reason']}")
    agree = report.get("clocks_agree") or {}
    if "host_vs_ea_seconds" in agree:
        verdict = "OK" if agree.get("agrees") else "MISMATCH"
        print(f"        host clock vs EA: {agree['host_vs_ea_seconds']:+.1f}s -> {verdict}"
              f"   (EA UTC {agree.get('ea_utc')})")
    if "bars_reason" in agree:
        print(f"        bars: {agree['bars_reason']}")
    if "last_m1_bar_utc" in agree:
        state = "OK" if agree.get("bar_clock_ok") else "STALE/MISMATCHED"
        print(f"        last M1 bar: {agree['last_m1_bar_utc']} "
              f"({agree['last_bar_age_minutes']:+.1f} min vs host) -> {state}")
    for symbol, eng in report["engines"].items():
        print()
        print(f"== {symbol}  ({eng['state_dir']}, {eng['log_lines']} log lines)")
        if not eng["log_lines"]:
            print("   no log lines in this window (engine was not running?)")
        for s in eng["shadows"]:
            b = s["bucket"]
            print(f"   SHADOW {s['ts_utc']}  {s['label']}  why={s['why']}")
            print(f"          buckets: London {b['London']:+d} | NewYork {b['NewYork']:+d}"
                  f"   (Tehran {s.get('tehran')})")
        for m in eng["shift_test"]:
            print(f"   shift {m['shift_h']:+d}h -> {m['why']} bucket becomes "
                  f"{m['bucket_after_shift']:+d}")
        if not eng["shadows"]:
            print("   no shadow-only mothers in the window")
        if eng.get("loss_streak"):
            print(f"   loss_streak={eng['loss_streak']} triggers={eng['triggers']}")
    deals = report.get("deals")
    if deals:
        print()
        if deals["status"] != "verified":
            print(f"DEALS : unavailable ({deals.get('reason')})")
        else:
            total = sum(v["deals"] for v in deals["per_symbol"].values())
            print(f"DEALS : {total} broker deals in the window "
                  f"(times as {deals['offset_label']})")
            for sym, v in sorted(deals["per_symbol"].items()):
                print(f"   {sym:<12} deals={v['deals']:>3}  net={v['net_usd']:+.2f} USD")
            if not total:
                print("   nothing traded on the broker in this window")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
