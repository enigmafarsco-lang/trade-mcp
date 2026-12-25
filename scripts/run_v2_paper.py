#!/usr/bin/env python3
"""FROZEN_V2 two-account MT5 paper trader (Arm A + Arm B, demo only).

Fresh, isolated from any other system: talks exclusively to FrozenV2EA.mq5 via
its own MQL5/Files/frozen_v2/ folder and dedicated magic numbers.  Uses the
hash-locked incremental twin of the frozen research engine
(``trade_mcp.v2_live_engine.FrozenV2Live``), so live order events match the
backtest tick-for-tick.

Accounts shown by the operator (Alpari-MT5-Demo, USD, 1:500, $10,000):
  Arm A (ICDF) -> login 53362907, magic 20261207
  Arm B (TP50) -> login 53362912, magic 20261212

Each account must be logged in on its own MT5 terminal (with FrozenV2EA.mq5
attached and InpAllowTrading=true), and each terminal has its own MQL5/Files
directory passed as --files-dir-a / --files-dir-b.

Default mode is DRY RUN (observes ticks and logs the orders it would send).
--execute enables real demo orders; non-demo accounts are refused on both the
Python and the MQL5 side.  LIVE (real money) remains prohibited.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import os
import signal
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from trade_mcp.v2_live_engine import WARMUP_TICKS, FrozenV2Live  # noqa: E402
from trade_mcp.v2_mt5_bridge import ARMS, BridgeError, FrozenV2MT5Bridge  # noqa: E402
from trade_mcp.v2_prereg_engine import FROZEN_V2, HASH_V2  # noqa: E402

STOP = threading.Event()
LOCK = threading.Lock()


def _utc(ts: float | None = None) -> str:
    return datetime.fromtimestamp(int(ts if ts is not None else time.time()),
                                  timezone.utc).isoformat()


def _log(state_dir: Path, arm: str, msg: str) -> None:
    line = f"[{_utc()}] [Arm {arm}] {msg}"
    with LOCK:
        print(line, flush=True)
        try:
            state_dir.mkdir(parents=True, exist_ok=True)
            with (state_dir / "paper.log").open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


def _append_jsonl(path: Path, row: dict[str, Any]) -> None:
    with LOCK, path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, separators=(",", ":")) + "\n")


def _load_warmup_rows(path: Path, limit: int) -> list[tuple[int, float, float]]:
    opener = gzip.open if path.suffix == ".gz" else open
    out: list[tuple[int, float, float]] = []
    with opener(path, "rt", encoding="utf-8") as f:
        r = csv.DictReader(f)
        for row in r:
            out.append((int(float(row["ts"])), float(row["bid"]), float(row["ask"])))
            if limit > 0 and len(out) >= limit:
                break
    return out


def _read_state(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _write_state(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _make_bridge(args: argparse.Namespace, arm: str) -> FrozenV2MT5Bridge:
    files_dir = getattr(args, f"files_dir_{arm.lower()}")
    if not files_dir:
        raise ValueError(f"--files-dir-{arm.lower()} is required")
    return FrozenV2MT5Bridge(
        files_dir, arm=arm,
        expected_login=getattr(args, f"login_{arm.lower()}"),
        magic=getattr(args, f"magic_{arm.lower()}"),
        symbol=args.symbol, folder=args.folder,
        timeout=args.timeout, stale_after=args.stale_after,
    )


def preflight(args: argparse.Namespace) -> int:
    ok = True
    for arm in args.selected_arms:
        try:
            br = _make_bridge(args, arm)
            info = br.verify()
            acct = info["account"]
            sym = info["symbol"]
            st = info["status"]
            print(f"Arm {arm}: OK login={acct['login']} demo={acct['demo']} "
                  f"balance={acct['balance']} leverage={acct['leverage']}:1 "
                  f"server={acct['server']} symbol={sym['symbol']} "
                  f"digits={sym['digits']} bid={sym['bid']} ask={sym['ask']} "
                  f"magic={br.magic} InpAllowTrading={st['allow_trading']}")
            if float(acct["balance"]) < 9000.0:
                print(f"Arm {arm}: WARNING balance {acct['balance']} < 9000 USD "
                      "(paper protocol expects $10,000 per arm)")
        except (BridgeError, ValueError) as exc:
            ok = False
            print(f"Arm {arm}: FAILED — {exc}")
    return 0 if ok else 1


def report(args: argparse.Namespace) -> int:
    t = FROZEN_V2["test"]
    for arm in ("A", "B"):
        sdir = Path(args.state_dir) / f"arm_{arm}"
        st = _read_state(sdir / "state.json")
        print(f"=== FROZEN_V2 Arm {arm} paper report (config {HASH_V2[:12]}) ===")
        if not st:
            print("  no state.json yet — no paper data")
            continue
        s = st.get("summary", {})
        weeks = float(st.get("weeks", 0.0))
        pf = float(s.get("pf_legs", 0.0))
        dd = float(s.get("maxdd_closed", 0.0))
        print(f"  login={st.get('login')} magic={st.get('magic')} "
              f"mode={st.get('mode')} ticks_1s={st.get('ticks_1s')} weeks={weeks:.2f}")
        print(f"  legs={s.get('n_legs')} baskets={s.get('n_baskets')} "
              f"net={s.get('net_usd')} pf_legs={pf} maxdd_closed={dd} "
              f"open_legs={s.get('open_legs')} verdict={st.get('verdict')}")
        ready = (weeks >= t["min_weeks"] and pf >= t["pass_pf_legs"]
                 and dd <= t["pass_maxdd_closed"] and st.get("verdict") == "RUNNING")
        if weeks < t["min_weeks"]:
            print(f"  PAPER_RUNNING (need >= {t['min_weeks']} weeks, "
                  f"PF_legs >= {t['pass_pf_legs']}, MaxDD_closed <= {t['pass_maxdd_closed']})")
        else:
            print("  PAPER_PASS" if ready else "  PAPER_FAIL")
    print("  LIVE remains prohibited until two independent forward passes "
          "have both met the frozen criteria and the operator explicitly orders LIVE.")
    return 0


def flatten(args: argparse.Namespace) -> int:
    for arm in args.selected_arms:
        try:
            br = _make_bridge(args, arm)
            res = br.flatten(dry_run=not args.execute)
            print(f"Arm {arm}: flatten {'EXECUTED' if args.execute else 'DRY RUN'} {res}")
        except (BridgeError, ValueError) as exc:
            print(f"Arm {arm}: flatten FAILED — {exc}")
            return 1
    return 0


def _replay_saved_ticks(engine: FrozenV2Live, ticks_path: Path) -> None:
    if not ticks_path.exists():
        return
    with ticks_path.open("r", encoding="utf-8") as f:
        r = csv.reader(f)
        for row in r:
            if len(row) >= 3:
                engine.on_tick(int(row[0]), float(row[1]), float(row[2]))


def run_arm(args: argparse.Namespace, arm: str) -> None:
    sdir = Path(args.state_dir) / f"arm_{arm}"
    sdir.mkdir(parents=True, exist_ok=True)
    journal = sdir / "journal.jsonl"
    ticks_path = sdir / "ticks_1s.csv"
    state_path = sdir / "state.json"

    br = _make_bridge(args, arm)
    info = br.verify()
    acct = info["account"]
    sym = info["symbol"]
    _log(sdir, arm, f"PREFLIGHT OK login={acct['login']} demo=True "
                    f"balance={acct['balance']} leverage={acct['leverage']}:1 "
                    f"symbol={sym['symbol']} digits={sym['digits']} "
                    f"tick_value={sym['tick_value']} magic={br.magic} "
                    f"mode={'EXECUTE' if args.execute else 'DRY_RUN'}")

    # Restore exact FROZEN_V2 state by replaying the persisted 1s tick stream.
    engine = FrozenV2Live(arm=arm, lot=args.lot)
    leg_tickets: dict[int, int] = {}
    started_epoch: float | None = None
    if journal.exists():
        with journal.open("r", encoding="utf-8") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if row.get("type") == "OPEN" and row.get("leg_ticket") and row.get("broker_ticket"):
                    leg_tickets[int(row["leg_ticket"])] = int(row["broker_ticket"])
                if row.get("type") == "START":
                    started_epoch = row.get("epoch")
    _replay_saved_ticks(engine, ticks_path)
    if engine.ready and started_epoch is None:
        started_epoch = time.time()
    _log(sdir, arm, f"STATE RESTORED ticks_1s={engine.i} ready={engine.ready} "
                    f"open_legs={engine.open_legs} mapped_tickets={len(leg_tickets)}")

    # Optional historical warm-up to prime tick-indexed GS/H1 windows before live.
    if not engine.ready and args.warmup_csv:
        rows = _load_warmup_rows(Path(args.warmup_csv), args.warmup_ticks)
        for ts, bid, ask in rows:
            engine.warmup_tick(ts, bid, ask)
        _log(sdir, arm, f"WARMUP CSV {args.warmup_csv} rows={len(rows)} "
                        f"ready={engine.ready} (no orders emitted)")

    if started_epoch is None:
        started_epoch = time.time()
        _append_jsonl(journal, {"type": "START", "epoch": started_epoch,
                                "utc": _utc(started_epoch), "arm": arm,
                                "login": acct["login"], "magic": br.magic,
                                "config_hash": HASH_V2, "lot": args.lot,
                                "mode": "EXECUTE" if args.execute else "DRY_RUN"})

    with ticks_path.open("a", encoding="utf-8") as tf:
        last_ts = engine.last_tick_t or 0
        last_status = 0.0
        last_reconcile = 0.0
        spreads: list[float] = []
        while not STOP.is_set():
            if args.max_runtime_hours > 0 and time.time() - started_epoch >= args.max_runtime_hours * 3600:
                _log(sdir, arm, "MAX RUNTIME reached; stopping arm")
                break
            try:
                t = br.tick()
            except BridgeError as exc:
                _log(sdir, arm, f"TICK ERROR {exc}")
                time.sleep(min(5.0, args.poll))
                continue
            ts, bid, ask = int(t["time"]), float(t["bid"]), float(t["ask"])
            if ts <= last_ts:
                time.sleep(min(0.2, args.poll))
                continue
            last_ts = ts
            spreads.append(ask - bid)
            tf.write(f"{ts},{bid},{ask}\n")
            tf.flush()
            if not engine.ready:
                engine.warmup_tick(ts, bid, ask)
                if not engine.ready:
                    continue
                _log(sdir, arm, f"WARMUP COMPLETE after {WARMUP_TICKS} 1s ticks "
                                f"(live order observation begins now)")
                continue
            events = engine.on_tick(ts, bid, ask)
            for ev in events:
                ev_out: dict[str, Any] = {"utc": _utc(ts), "ts": ts, "arm": arm, **ev}
                try:
                    if ev["type"] == "OPEN_LEG":
                        res = br.open_leg(ev["side"], ev["volume"], dry_run=not args.execute)
                        btk = int(res.get("ticket", 0)) if not args.execute else 0
                        leg_tickets[int(ev["leg_ticket"])] = btk
                        ev_out["broker_ticket"] = btk
                        ev_out["broker_response"] = res
                    elif ev["type"] == "CLOSE_LEG":
                        btk = leg_tickets.pop(int(ev["leg_ticket"]), 0)
                        ev_out["broker_ticket"] = btk
                        if btk:
                            ev_out["broker_response"] = br.close_position(btk, dry_run=not args.execute)
                        else:
                            ev_out["broker_response"] = {"skipped": "no broker ticket"}
                    _append_jsonl(journal, ev_out)
                    if ev["type"] in ("OPEN_LEG", "CLOSE_LEG"):
                        tag = "EXEC" if args.execute else "DRY_RUN"
                        _log(sdir, arm, f"[{tag}] {ev['type']} leg={ev['leg_ticket']} "
                                        f"{ev['side']} vol={ev['volume']} "
                                        f"px={ev['price']} reason={ev.get('reason', 'ENTRY')} "
                                        f"broker_ticket={ev_out.get('broker_ticket')}")
                except BridgeError as exc:
                    ev_out["error"] = str(exc)
                    _append_jsonl(journal, ev_out)
                    _log(sdir, arm, f"ORDER ERROR {ev['type']} leg={ev['leg_ticket']}: {exc}")
                if ev["type"] == "HALT":
                    _log(sdir, arm, f"ENGINE HALT {ev['verdict']} — no further orders")
            now = time.time()
            if now - last_reconcile >= 60.0:
                last_reconcile = now
                try:
                    pos = br.positions()
                    known = set(leg_tickets.values()) - {0}
                    extra = [p["ticket"] for p in pos if int(p["ticket"]) not in known]
                    if extra:
                        _log(sdir, arm, f"RECONCILE WARNING: unmanaged broker tickets "
                                        f"with our magic: {extra}")
                except BridgeError as exc:
                    _log(sdir, arm, f"RECONCILE ERROR {exc}")
            if now - last_status >= 10.0:
                last_status = now
                weeks = (now - started_epoch) / (7 * 86400)
                s = engine.summary()
                _write_state(state_path, {
                    "arm": arm, "config_hash": HASH_V2, "login": acct["login"],
                    "magic": br.magic, "symbol": sym["symbol"], "lot": args.lot,
                    "mode": "EXECUTE" if args.execute else "DRY_RUN",
                    "verdict": engine.verdict, "ready": engine.ready,
                    "started_epoch": started_epoch, "weeks": round(weeks, 4),
                    "last_tick_utc": _utc(ts), "ticks_1s": engine.i,
                    "open_legs": engine.open_legs, "mapped_tickets": len(leg_tickets),
                    "spread_median": (sorted(spreads)[len(spreads) // 2] if spreads else 0.0),
                    "spread_max": max(spreads) if spreads else 0.0,
                    "summary": s["summary"], "flags": s["flags"],
                    "monthly": s["monthly"], "updated_utc": _utc(now),
                })
            time.sleep(args.poll)
        # Persist final state; do NOT silently close broker positions on stop.
        s = engine.summary()
        _write_state(state_path, {
            "arm": arm, "config_hash": HASH_V2, "login": acct["login"],
            "magic": br.magic, "symbol": sym["symbol"], "lot": args.lot,
            "mode": "EXECUTE" if args.execute else "DRY_RUN",
            "verdict": engine.verdict, "ready": engine.ready,
            "started_epoch": started_epoch,
            "weeks": round((time.time() - started_epoch) / (7 * 86400), 4),
            "last_tick_utc": _utc(last_ts), "ticks_1s": engine.i,
            "open_legs": engine.open_legs, "mapped_tickets": len(leg_tickets),
            "summary": s["summary"], "flags": s["flags"],
            "monthly": s["monthly"], "updated_utc": _utc(),
        })
        _log(sdir, arm, f"STOPPED ticks_1s={engine.i} open_legs={engine.open_legs} "
                        f"verdict={engine.verdict}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="FROZEN_V2 two-account MT5 paper trader")
    ap.add_argument("--files-dir-a", default=os.environ.get("V2_FILES_DIR_A", ""),
                    help="MQL5/Files of the MT5 terminal logged into Arm A (53362907)")
    ap.add_argument("--files-dir-b", default=os.environ.get("V2_FILES_DIR_B", ""),
                    help="MQL5/Files of the MT5 terminal logged into Arm B (53362912)")
    ap.add_argument("--login-a", type=int, default=ARMS["A"]["login"])
    ap.add_argument("--login-b", type=int, default=ARMS["B"]["login"])
    ap.add_argument("--magic-a", type=int, default=ARMS["A"]["magic"])
    ap.add_argument("--magic-b", type=int, default=ARMS["B"]["magic"])
    ap.add_argument("--symbol", default="XAUUSD_i", help="broker gold symbol")
    ap.add_argument("--folder", default="frozen_v2", help="EA folder inside MQL5/Files")
    ap.add_argument("--lot", type=float, default=0.01)
    ap.add_argument("--arm", choices=("A", "B", "AB"), default="AB")
    ap.add_argument("--state-dir", default="state_v2_paper")
    ap.add_argument("--poll", type=float, default=1.0, help="seconds between 1s ticks")
    ap.add_argument("--timeout", type=float, default=10.0)
    ap.add_argument("--stale-after", type=float, default=15.0)
    ap.add_argument("--warmup-csv", default="",
                    help="optional 1s CSV (ts,bid,ask) to prime GS/H1 windows")
    ap.add_argument("--warmup-ticks", type=int, default=12000)
    ap.add_argument("--max-runtime-hours", type=float, default=0.0)
    ap.add_argument("--execute", action="store_true",
                    help="actually send demo orders (default: dry run, ORDERS=0)")
    ap.add_argument("--verify-only", action="store_true",
                    help="check EA connection, account login and demo mode, then exit")
    ap.add_argument("--report", action="store_true",
                    help="print paper pass/fail report from saved state, then exit")
    ap.add_argument("--flatten", action="store_true",
                    help="emergency close of all positions carrying our arm magic")
    args = ap.parse_args(argv)
    selected = ("A", "B") if args.arm == "AB" else (args.arm,)
    args.selected_arms = selected

    if args.report:
        return report(args)
    if args.flatten:
        return flatten(args)
    if args.verify_only:
        return preflight(args)
    a_dir = args.files_dir_a
    b_dir = args.files_dir_b
    if "A" in selected and not a_dir:
        ap.error("--files-dir-a (or V2_FILES_DIR_A) is required for Arm A")
    if "B" in selected and not b_dir:
        ap.error("--files-dir-b (or V2_FILES_DIR_B) is required for Arm B")
    if ("A" in selected and "B" in selected
            and Path(a_dir).expanduser().resolve() == Path(b_dir).expanduser().resolve()):
        ap.error("Arm A and Arm B must use two separate MT5 terminals / MQL5/Files directories")

    signal.signal(signal.SIGTERM, lambda *_: STOP.set())
    signal.signal(signal.SIGINT, lambda *_: STOP.set())
    print(f"FROZEN_V2 paper trader config_hash={HASH_V2[:12]} "
          f"mode={'EXECUTE (DEMO ONLY)' if args.execute else 'DRY_RUN (ORDERS=0)'} "
          f"arms={','.join(selected)} symbol={args.symbol} lot={args.lot}")
    threads = [threading.Thread(target=run_arm, args=(args, arm), name=f"v2-arm-{arm}")
               for arm in selected]
    for th in threads:
        th.start()
    try:
        while any(th.is_alive() for th in threads):
            for th in threads:
                th.join(0.5)
    except KeyboardInterrupt:
        STOP.set()
    for th in threads:
        th.join()
    print("FROZEN_V2 paper trader stopped. LIVE remains prohibited until two "
          "independent forward passes meet the frozen criteria.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
