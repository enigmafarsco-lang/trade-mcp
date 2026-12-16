#!/usr/bin/env python3
"""اگر موتور در ۱۲ ساعت گذشته روشن بود، روی دادهٔ ذخیره‌شده چه می‌کرد؟

Replay the LIVE champion engine over a window of SAVED data — the M1 export in
MQL5/Files (or the EA's own M1 history, or saved tick files, in that order) — and
print what it would have opened. Nothing is sent to MetaTrader: no order, no
modification, no close.

    python3 scripts/replay_last_hours.py --worker btc_demo --hours 12
    python3 scripts/replay_last_hours.py --symbol XAUUSD_i --hours 12 --json out.json

Exit codes: 0 = replayed, 2 = no data / no layout (the reason is printed; an
empty result is never reported as "no trades today").
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

WORKERS = {"gold_demo": "XAUUSD_i", "brent_demo": "BRN_i",
           "btc_demo": "BITCOIN_i", "eth_demo": "ETHEREUM_i"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Replay the live engine on saved bars")
    ap.add_argument("--worker", default="", help="gold_demo|brent_demo|btc_demo|eth_demo")
    ap.add_argument("--symbol", default="", help="e.g. XAUUSD_i (instead of --worker)")
    ap.add_argument("--hours", type=float, default=12.0)
    ap.add_argument("--files-dir", default="")
    ap.add_argument("--ea-tail", action="store_true",
                    help="ask the EA (read-only) for M1 bars after the newest "
                         "saved CSV, so a replay of TODAY is possible")
    ap.add_argument("--json", default="", help="write the full result here")
    a = ap.parse_args(argv)

    from trade_mcp import tape_replay as tr

    if a.worker:
        res = tr.replay_for_worker(ROOT, a.worker, hours=a.hours,
                                   files_dir=a.files_dir or None,
                                   ea_tail=a.ea_tail)
    elif a.symbol:
        fd = (a.files_dir or os.environ.get("TRADE_MCP_FILES_DIR")
              or os.environ.get("FILES_DIR") or "")
        if not fd:
            print("STOP: no MQL5/Files (pass --files-dir or set TRADE_MCP_FILES_DIR)")
            return 2
        layout_path = next((p for p in (ROOT / "champions-offline").glob(
            f"live_state*/layout.json") if json.loads(p.read_text()).get("symbol") == a.symbol),
            None)
        layout = json.loads(layout_path.read_text()) if layout_path else None
        rates_fn = None
        if a.ea_tail:
            from trade_mcp.bridge.file import FileBridge

            bridge = FileBridge(fd, timeout=8.0)

            def _ea_rates(count: int) -> list:
                data = bridge.request("rates", symbol=a.symbol, timeframe="M1",
                                      count=int(count))
                rates = data.get("rates") if isinstance(data, dict) else data
                return list(rates or [])

            rates_fn = _ea_rates
        res = tr.replay_window(fd, a.symbol, hours=a.hours, layout=layout,
                               rates_fn=rates_fn)
    else:
        print("STOP: pass --worker or --symbol")
        return 2

    print(f"=== replay {res.get('symbol')} · {a.hours:g}h · source={res.get('source') or '—'}")
    for note in res.get("notes") or []:
        print(f"    note: {note}")
    data = res.get("data") or {}
    if data:
        print(f"    data: {data.get('bars')} bars, {data.get('first_utc')} .. "
              f"{data.get('last_utc')} (window from {data.get('window_from_utc')})")
    if not res.get("ok"):
        print(f"CANNOT REPLAY: {res.get('error')}")
        if a.json:
            Path(a.json).write_text(json.dumps(res, ensure_ascii=False, indent=1))
        return 2
    print(f"    mothers={res.get('mothers')} children={res.get('children')} "
          f"orders={res.get('orders')}")
    # Which engines were actually looking: "0 mothers" across one engine and
    # across ten are very different statements.
    engs = res.get("engines") or []
    if engs:
        print(f"    engines looking: {len(engs)} ({', '.join(map(str, engs))})")
    # The 3-loss chain cooldown forbids EVERY mother for 3000 candles; a replay
    # that does not carry it would call a forbidden signal a missed one.
    ch = res.get("chain") or {}
    if ch.get("cooldown_applied"):
        state = "expired before this window"
        if ch.get("active_at_window_end"):
            left = max(0, int(ch.get("blocks_until_bar") or 0) - int(time.time() // 60))
            state = f"ACTIVE: no mother may open for {left} more minutes"
        print(f"    chain: triggers={ch.get('triggers')} "
              f"cooldown={ch.get('cooldown_candles')} bars -> {state}")
    else:
        # Saying "no chain" matters as much as saying "chain active": the
        # champion algorithm runs with --no-chain, so a replay that applied it
        # would invent skipped mothers.
        print(f"    chain: OFF, matching the live engine ({res.get('chain_source')})"
              if res.get("chain_source") else "    chain: OFF (live setting unknown)")
    print(f"    min_h1_atr={res.get('min_h1_atr')}")
    for g in res.get("gaps") or []:
        print(f"    HOLE: {g['from']}Z..{g['to']}Z ({g['minutes']} min) — "
              f"the H1 look-back is short across it")
    # Why signals were dropped: "0 mothers" is only meaningful next to the
    # reason. A veto list that says "bad-hour London" is a strategy decision;
    # an empty one with mothers_skipped > 0 is a bug.
    for v in res.get("vetoes") or []:
        print(f"    veto: {v}")
    snap = res.get("snapshot") or {}
    for key in ("m5", "h1"):
        s = snap.get(key) or {}
        if s:
            print(f"    {key}: {s.get('status')}  bar={s.get('bar_utc')}  "
                  f"atr={s.get('atr_m5') or s.get('atr_h1')}")
    for line in (res.get("engine_log") or [])[-6:]:
        print(f"    log: {line}")
    for t in res.get("trades") or []:
        print(f"    {t['opened_utc']}  {t['side']:<4} {t['volume']}  sl={t['sl']}  "
              f"{t['comment']}  -> {t['closed_utc'] or 'still open'} "
              f"{t.get('why_closed') or ''}")
    if not res.get("trades"):
        print("    0 orders in this window — the data and layout above are the proof "
              "it had a chance to trade")
    if a.json:
        Path(a.json).write_text(json.dumps(res, ensure_ascii=False, indent=1))
        print(f"wrote {a.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
