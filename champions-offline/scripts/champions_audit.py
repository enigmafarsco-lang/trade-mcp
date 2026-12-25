#!/usr/bin/env python3
"""Why did a mother stay shadow-only? What else traded in the last 24 h?

Read-only: it never opens, closes or sends anything. It prints, for the window:

  * per engine: how many mothers were opened, refused (shadow) or really sent,
    and which log files were read (the engine archives its log on every start,
    so a 24 h window usually spans several files);
  * each shadow-only mother with the filter that refused it (bad hour, chain
    cooldown, spread) and its session bucket in London / New York, with the
    Tehran time next to it;
  * a shift test: the same bad-hour rule applied to log times moved by ±1 h and
    ±2 h. If the bucket stays in the bad list, no clock correction would have
    allowed that trade;
  * a clock cross-check: the measured broker offset, the host clock against the
    EA's own UTC stamp, and the newest M1 bar converted from server time to UTC
    before it is called stale;
  * MT5 deal history for every champion magic, so "was there any other trade?"
    is answered by the broker, not by the log.

Usage (from the repo root) — the short wrapper is `bash scripts/audit`:

  bash scripts/audit                 # 24 h
  bash scripts/audit 6               # 6 h
  bash scripts/audit 24 BITCOIN_i

  .venv/bin/python champions-offline/scripts/champions_audit.py --hours 24 --json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp import broker_clock as bc                     # noqa: E402
from trade_mcp.shadow_audit import shadow_audit             # noqa: E402


def clocks_agree(report: dict) -> bool:
    """True when every engine that could be checked agreed with the EA clock.

    An engine with no EA heartbeat is "not measured", which is not a mismatch.
    """
    for eng in (report.get("engines") or {}).values():
        clock = eng.get("clock") or {}
        if clock.get("agrees") is False or clock.get("bar_clock_ok") is False:
            return False
    return True


def deals_report(report: dict) -> str:
    """One line: how many broker deals closed in the window, and the net."""
    deals = report.get("deals") or {}
    if deals.get("status") != "verified":
        return f"unavailable ({deals.get('reason')})"
    per = deals.get("per_symbol") or {}
    total = sum(v.get("deals", 0) for v in per.values())
    if not total:
        return "0 broker deals in the window (nothing closed — by anyone, any magic)"
    net = sum(v.get("net_usd", 0.0) for v in per.values())
    parts = ", ".join(f"{s} {v['deals']} net={v['net_usd']:+.2f}" for s, v in sorted(per.items()))
    return f"{total} broker deals, net {net:+.2f} USD ({parts})"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hours", type=float, default=24.0)
    ap.add_argument("--symbol", default="ALL")
    ap.add_argument("--files-dir", default="")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    files_dir = a.files_dir or bc.resolve_files_dir(ROOT) or ""
    print(f"reading {files_dir or 'no MQL5/Files dir'} …", flush=True)
    report = shadow_audit(ROOT, hours=float(a.hours), symbol=a.symbol,
                          files_dir=files_dir)
    if a.json:
        print(json.dumps(report, ensure_ascii=False, indent=1, default=str))
        return 0

    now = report.get("now") or {}
    print(f"WINDOW: last {a.hours:g}h (since {report['since_utc']})")
    print(f"CLOCK : UTC {now.get('utc')} | Tehran {now.get('tehran')} | "
          f"broker {now.get('srv') or 'not measured'} ({now.get('srv_label') or 'UTC?'})")

    for symbol, eng in (report.get("engines") or {}).items():
        files = eng.get("log_files") or []
        print()
        print(f"== {symbol}  ({eng['state_dir']}, {eng['log_lines']} log lines from "
              f"{len(files)} file(s): {', '.join(files) or '-'})")
        st = eng.get("status") or {}
        if st:
            bits = []
            if st.get("dry_run") is True:
                bits.append("PAPER — the engine is running with dry_run=True: "
                            "it never sends an order to MetaTrader")
            elif st.get("live") is True:
                bits.append("LIVE — dry_run=False: orders go to MetaTrader")
            else:
                bits.append("not started (no LIVE line)")
            if st.get("stop_file"):
                bits.append("a STOP file is holding it down")
            if not st.get("layout_exists"):
                bits.append("no layout.json — it cannot trade until one exists")
            alive = st.get("process_alive")
            if alive is True:
                bits.append("process: running (" + str(st.get("process_note") or "") + ")")
            elif alive is False:
                bits.append("process: NOT RUNNING — nothing is trading this symbol"
                            + (" (the LIVE line is history)" if st.get("live_line") else ""))
            else:
                bits.append("process: cannot tell from here")
            # A trade loop nests its wait inside the position poll, so the log is
            # silent between signals on every healthy engine. Only a log older
            # than the broker's newest bar is real evidence of silence.
            fresh_bar = ((eng.get("clock") or {}).get("bar_clock_ok") or
                         (eng.get("clock") or {}).get("last_bar_age_minutes") is not None)
            if st.get("last_line_age_minutes") is not None:
                age = st["last_line_age_minutes"]
                bits.append(f"last log line {age:.1f} min ago")
                # "LIVE" comes from a line that may be hours old. A log that has
                # said nothing for half an hour is a WARNING, not a state.
                if age > 15 and not fresh_bar:
                    bits.append("SILENT — no line for over 15 min and the bars are "
                                "not fresh either: check the EA connection")
                elif age > 15:
                    bits.append("quiet for over 15 min — normal between signals; the "
                                "M1 bars are current, so it is listening")
            print("   engine: " + " | ".join(bits))
        csvc = eng.get("csv_clock")
        if csvc:
            flag = "  [STALE FILE]" if csvc.get("stale") else ""
            print(f"   csv clock: {csvc['file']} — last bar {csvc['last_bar_as_stamped']}, "
                  f"file {csvc['file_mtime']} ({csvc['ahead_minutes']:+.1f} min){flag}")
            print(f"      {csvc['verdict']}")
        oh = eng.get("open_hours") or {}
        if oh:
            if oh.get("hours_allowed"):
                print(f"   tradeable hours (next {oh.get('window_hours')}h, this "
                      f"layout): {oh['hours_allowed']}/{oh.get('window_hours')} — next "
                      f"{', '.join(oh.get('next_allowed_utc') or [])}")
            else:
                print("   tradeable hours (next 24h, this layout): NONE — the bad-hour "
                      "list blocks every hour, so no signal can become an order "
                      "until the layout is re-learnt")
        print(f"   mothers opened={eng.get('mothers_opened', 0)} "
              f"skipped={eng.get('mothers_skipped', 0)} "
              f"shadow={len(eng.get('shadows') or [])} "
              f"real-orders={eng.get('orders_seen_in_log', 0)}")
        clock = eng.get("clock") or {}
        if clock.get("host_minus_ea_seconds") is not None:
            print(f"   clock host-vs-EA: {clock['host_minus_ea_seconds']:+.1f}s -> "
                  f"{'OK' if clock.get('agrees') else 'MISMATCH'}")
        if clock.get("last_m1_bar_utc"):
            print(f"   last M1 bar: {clock['last_m1_bar_utc']} UTC "
                  f"({clock.get('last_bar_age_minutes'):+.1f} min vs host) -> "
                  f"{'OK' if clock.get('bar_clock_ok') else 'STALE/MISMATCHED'}"
                  + (f"   [{clock['bar_clock_note']}]" if clock.get("bar_clock_note") else ""))
        elif clock.get("bars_reason"):
            print(f"   bars: {clock['bars_reason']}")
        if not eng.get("log_lines"):
            print("   no log lines in this window (engine was not running?)")
        ls = eng.get("logged_session_math")
        if ls:
            print(f"   engine's own session line: logged bucket {ls['logged_bucket']:+d} "
                  f"at {ls['utc_in_line']} UTC -> honest bucket "
                  f"{ls['bucket_from_log_utc']:+d} ({ls['note']})")
            others = [p for p in (ls.get("pairs") or [])
                      if p.get("session") != ls.get("session")]
            if others:
                print("   second opinion on the same clock: " + "; ".join(
                    f"{p['session']} logged {p['logged_bucket']:+d} -> honest "
                    f"{p['bucket_from_log_utc']:+d} "
                    f"({'agrees' if p['agrees'] else 'DISAGREES'})" for p in others))
        ls_spread = eng.get("logged_spread")
        if ls_spread:
            print(f"   engine's spread check: spread={ls_spread['spread']:.5f} "
                  f"max={ls_spread['max_spread']} -> "
                  f"{'BLOCKS entries' if ls_spread['blocks'] else 'does not block'}")
        for row in eng.get("trade_lifecycle") or []:
            if row.get("closed_utc"):
                ret = row.get("close_retcode") or {}
                ret_txt = (f"  [{ret.get('retcode')} {ret.get('retcode_text')}]"
                           if isinstance(ret, dict) and ret.get("retcode") else "")
                print(f"   TRADE {row['ticket']} opened {row['opened_utc']} {row['side']} "
                      f"vol={row['volume']} -> closed {row['closed_utc']} by "
                      f"{row['closed_by']}{ret_txt}")
            else:
                print(f"   TRADE {row['ticket']} opened {row['opened_utc']} {row['side']} "
                      f"vol={row['volume']} -> NO closing line in the log "
                      f"(check OPEN above)")
        for s in eng.get("shadows") or []:
            b = s.get("bucket") or {}
            print(f"   SHADOW {s.get('ts_utc')}  {s.get('label')}  why={s.get('why')}")
            print(f"          buckets: London {b.get('London', 0):+d} | "
                  f"NewYork {b.get('NewYork', 0):+d}   (Tehran {s.get('tehran')})")
            print(f"          layout bad hours: {eng.get('bad_buckets')}")
            if s.get("clock_verdict"):
                print(f"          verdict: {s['clock_verdict']}")
            # The shifts are arithmetic on a HYPOTHESIS: "if the engine's clock
            # were off by an hour". Printing them without saying whether a shift
            # would change the skip turned them into an accusation — "COULD have
            # refused it" — that contradicts a verdict saying the clock is fine.
            own = [m for m in (eng.get("shift_test") or [])
                   if m.get("ts_utc") == s.get("ts_utc")]
            if own:
                if s.get("real_reason") or "COULD have refused" in (s.get("clock_verdict") or ""):
                    print(f"          if the clock were off (hypothesis, not evidence): "
                          + ", ".join(f"{m['shift_h']:+d}h -> {m['bucket_after_shift']:+d}"
                                      for m in own))
                else:
                    print("          if the clock were off: no shift avoids the refusal "
                          "(see the verdict above)")
        if eng.get("loss_streak"):
            print(f"   loss_streak={eng['loss_streak']} triggers={eng.get('triggers')}")

    # Trades that never closed come FIRST: they are invisible in the deal
    # history, and they are what "positions that did not close" means.
    op = report.get("open_positions") or {}
    print()
    if op.get("status") != "verified":
        print(f"OPEN  : unavailable ({op.get('reason')})")
    else:
        rows = op.get("rows") or []
        if not rows:
            print("OPEN  : no open position right now (nothing left unclosed)")
        else:
            print(f"OPEN  : {len(rows)} position(s) still open — champion "
                  f"{op.get('champion_open', 0)}, other {op.get('other_open', 0)}")
            for r in rows:
                age = r.get("age_hours")
                flag = "  ⚠ CHAMPION" if r["champion"] else ""
                if age is not None and r["champion"] and age >= 8:
                    flag += "  ⚠ old — check the SL"
                age_txt = f" ({age:.1f}h open)" if age is not None else ""
                print(f"   {r['opened_utc']}  {r['symbol']:<12} {str(r['side']):<4} "
                      f"vol={r['volume']} magic={r['magic']} ticket={r['ticket']} "
                      f"open={r['price_open']} sl={r['sl']} "
                      f"profit={r['profit']}{age_txt}{flag}")

    deals = report.get("deals") or {}
    print()
    print(f"DEALS : {deals_report(report)}")
    if deals.get("note"):
        print(f"   note: {deals['note']}")
    per = deals.get("per_symbol") or {}
    for sym, v in sorted(per.items()):
        print(f"   {sym:<12} deals={v['deals']:>3}  net={v['net_usd']:+.2f} USD "
              f"(champion {v.get('champion_deals', 0)}, other "
              f"{v.get('other_deals', 0)}) (server time, {deals.get('offset_label')})")
    other = deals.get("other") or {}
    if other.get("deals"):
        print(f"   NOT ours: {other['deals']} deal(s) net {other['net_usd']:+.2f} USD "
              f"(manual / another EA — magic not in the champion set)")
        for r in other.get("rows") or []:
            print(f"      {r['closed_utc']} {r['symbol']} magic={r['magic']} "
                  f"ticket={r['ticket']} net={r['profit']:+.2f}")
    if any(s.get("server_clock_bug") for e in (report.get("engines") or {}).values()
           for s in (e.get("shadows") or [])):
        print()
        print("VERDICT: at least one shadow-only mother was refused because the "
              "engine read the EA's broker-server clock as UTC. Those refusals are "
              "a defect (fixed in champions_live_trader.measure_server_offset), "
              "not a strategy decision.")
    return 0 if clocks_agree(report) else 3


if __name__ == "__main__":
    raise SystemExit(main())
