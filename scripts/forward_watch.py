#!/usr/bin/env python3
"""Walk-forward watch: export today's ticks, replay only the forward window, log the result.

The six-month replays are in-sample: every parameter was in front of us. A forward
test answers the only question that is left -- does the configuration keep working on
ticks that did not exist when it was chosen?

Each run:

  1. exports any missing ticks for the last ``--days`` (+ warmup) through MT5,
  2. replays ONLY that window with the chosen arm,
  3. appends one line per run to a JSONL log and prints the running totals.

``--day-from`` only selects which tick files are read (the warmup days are still read
so the indicators are seeded); ``--start/--end`` is what limits the REPORTED trades to
the forward window, so warmup-day trades never pollute the score.

    PYTHONPATH=src python3 scripts/forward_watch.py \
        --symbol "MICRON TECH CFD_i" --ref-spread 0.57 \
        --drop-engines "MACRO_WAVE,NEWS_SHOCK,ZSCORE_MR" --days 7

Run it once a day (cron) and judge after 3-4 weeks, not after one day:

    # every weekday at 22:15 local time
    15 22 * * 1-5 cd ~/arena-965dc88e-trade-mcp && \
      PYTHONPATH=src python3 scripts/forward_watch.py --symbol "MICRON TECH CFD_i" \
        --ref-spread 0.57 --drop-engines "MACRO_WAVE,NEWS_SHOCK,ZSCORE_MR" >> out/forward.log 2>&1

Decision rule (fixed in advance, so it cannot be renegotiated later):
    net per trade >= +0.10$ over >= 100 trades  -> the edge is real, keep going
    net per trade <= 0                          -> close it
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from simple_report import _arm, _block  # noqa: E402


def _safe(symbol: str) -> str:
    return "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in symbol)


def _run(cmd: list[str], label: str) -> int:
    print(f"\n$ {' '.join(cmd)}", flush=True)
    proc = subprocess.run(cmd, cwd=str(ROOT))
    if proc.returncode != 0:
        print(f"[ERROR] {label} failed with exit {proc.returncode}", file=sys.stderr, flush=True)
    return proc.returncode


def _engines(waves: list[dict]) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for w in waves:
        eng = str(w.get("engine_label") or w.get("engine") or "?")
        row = out.setdefault(eng, {"trades": 0, "net": 0.0})
        row["trades"] += 1
        row["net"] = round(row["net"] + float(w.get("net_pnl_usd") or 0.0), 2)
    return out


def _read_log(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbol", required=True)
    ap.add_argument("--ref-spread", type=float, required=True,
                    help="pin the reference spread, exactly like the reference replay")
    ap.add_argument("--model", default="v5_m5_pullback")
    ap.add_argument("--drop-engines", default="MACRO_WAVE,NEWS_SHOCK,ZSCORE_MR")
    ap.add_argument("--days", type=int, default=7, help="forward window length")
    ap.add_argument("--warmup-days", type=int, default=3)
    ap.add_argument("--data-dir", default="data_ticks")
    ap.add_argument("--out-dir", default="out")
    ap.add_argument("--log", default="", help="default out/forward_<symbol>.jsonl")
    ap.add_argument("--skip-export", action="store_true", help="replay the ticks already on disk")
    ap.add_argument("--arm-file", default="",
                    help="skip export+replay and just score this JSON (back-fill a past window)")
    args = ap.parse_args(argv)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    safe = _safe(args.symbol)
    log_path = Path(args.log) if args.log else out_dir / f"forward_{safe}.jsonl"

    today = datetime.now(timezone.utc).date()
    day_to = (today + timedelta(days=1)).isoformat()
    day_from = (today - timedelta(days=args.days)).isoformat()

    arm_path = Path(args.arm_file) if args.arm_file else out_dir / f"forward_{safe}_{today.isoformat()}.json"

    if not args.arm_file:
        if not args.skip_export:
            export_from = (today - timedelta(days=args.days + args.warmup_days)).isoformat()
            rc = _run([sys.executable, "scripts/export_bridge_ticks.py",
                       "--symbols", args.symbol, "--from", export_from, "--to", day_to,
                       "--out-dir", args.data_dir, "--resolution", "1"], "tick export")
            if rc != 0:
                print("[WARN] export failed; scoring whatever ticks are already on disk",
                      file=sys.stderr, flush=True)
        rc = _run([sys.executable, "scripts/replay_recorded_ticks.py",
                   "--logs-dir", args.data_dir, "--symbols", args.symbol,
                   "--hours-mode", "spec", "--model", args.model,
                   "--ref-spread", f"{args.ref_spread:g}",
                   "--day-from", day_from, "--day-to", day_to,
                   "--start", day_from, "--end", day_to,
                   "--warmup-days", str(args.warmup_days),
                   "--drop-engines", args.drop_engines,
                   "--out", str(arm_path)], "forward replay")
        if rc != 0:
            return 1

    if not arm_path.exists():
        print(f"[ERROR] no arm file at {arm_path}", file=sys.stderr)
        return 1
    arms = _arm(arm_path)
    waves = arms.get(args.symbol) or next(iter(arms.values()), [])
    block = _block(waves)

    print(f"\n=== forward window {day_from} .. {today.isoformat()} | {args.symbol} ===")
    if not block["n"]:
        print("no closed trades in this window")
    else:
        print(f"trades={block['n']}  W/L={block['wins']}/{block['losses']}  "
              f"win={block['win_pct']:.1f}%  net={block['net']:+.2f}$  "
              f"per trade={block['per_trade']:+.2f}$")
        for eng, row in sorted(_engines(waves).items(), key=lambda kv: -kv[1]["net"]):
            print(f"  {eng:24s} {int(row['trades']):4d} trades  {row['net']:+9.2f}$")

    entry = {
        "asof": today.isoformat(),
        "from": day_from,
        "to": day_to,
        "symbol": args.symbol,
        "ref_spread": args.ref_spread,
        "drop_engines": args.drop_engines,
        "trades": int(block["n"]),
        "wins": int(block["wins"]),
        "losses": int(block["losses"]),
        "win_pct": round(float(block["win_pct"]), 2),
        "net": round(float(block["net"]), 2),
        "per_trade": round(float(block["per_trade"]), 4),
        "engines": _engines(waves),
    }
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    rows = _read_log(log_path)
    total_trades = sum(r.get("trades", 0) for r in rows)
    total_net = sum(float(r.get("net", 0.0)) for r in rows)
    per_trade = (total_net / total_trades) if total_trades else 0.0
    print(f"\n--- running total over {len(rows)} run(s) in {log_path} ---")
    print(f"trades={total_trades}  net={total_net:+.2f}$  per trade={per_trade:+.3f}$")
    if total_trades < 100:
        print(f"[PENDING] {100 - total_trades} more trades before the rule can fire")
    elif per_trade >= 0.10:
        print("[KEEP] the edge survives on unseen ticks")
    elif per_trade <= 0.0:
        print("[CLOSE] no edge on unseen ticks")
    else:
        print("[MEH] break-even: not worth the risk")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
