#!/usr/bin/env python3
"""Multi-day driver: run the SL-floor (G1) and entry-gate (G2) audits across
many days and print one aggregated table.

This is the measurement gate for every Studio-bound change: a candidate must
be positive (or at least harmless) on MULTIPLE days, not one afternoon. The
journals span all history; each exported window filters to its own day.

Day folders are discovered under --analysis-root (pattern: <day>_*), or created
on demand with --export-missing via export_tick_window.py (needs the raw
s1_ticks_* logs locally; windows default to 00:00-23:59 and may be strided to
fit --max-rows, which the exporter records in summary.json).

Read-only. Never touches MT5, never sends orders.

Example:
  python3 scripts/audit_multi_day.py \
      --analysis-root reports/analysis \
      --journal logs/gold_demo_v5_trades.jsonl --journal logs/multi_symbol_aw_v5_trades.jsonl \
      --days 2026-11-25,2026-11-26,2026-11-27,2026-11-28,2026-11-29,2026-11-30 --export-missing
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


def _span_minutes(window: Path) -> float:
    try:
        meta = json.loads((window / "summary.json").read_text(encoding="utf-8"))
        def mins(x):
            h, m = (int(v) for v in str(x).split(":")[:2])
            return h * 60 + m
        return float(mins(meta.get("to_utc", "24:00")) - mins(meta.get("from_utc", "00:00")))
    except Exception:
        return 0.0


def find_window(root: Path, day: str):
    cands = [p for p in sorted(root.glob(f"{day}_*")) if p.is_dir() and (p / "summary.json").exists()]
    if not cands:
        cands = [p for p in sorted(root.glob(f"{day}*")) if p.is_dir() and (p / "summary.json").exists()]
    if not cands:
        return None
    if len(cands) > 1:
        best = max(cands, key=_span_minutes)
        spans = ", ".join(f"{p.name}={_span_minutes(p):.0f}m" for p in cands)
        print(f"[window] {day}: {len(cands)} candidates ({spans}) -> using widest: {best.name}")
        return best
    return cands[0]


def run_json(script: Path, window: Path, journals: list[Path], extra: list[str]) -> dict | None:
    cmd = [sys.executable, str(script), "--analysis-dir", str(window), "--json"]
    for j in journals:
        cmd += ["--journal", str(j)]
    cmd += extra
    p = subprocess.run(cmd, capture_output=True, text=True)
    for line in p.stdout.splitlines():
        if line.startswith("JSON_RESULTS "):
            try:
                return json.loads(line[len("JSON_RESULTS "):])
            except json.JSONDecodeError:
                return None
    sys.stderr.write(f"[warn] {script.name} on {window.name}: no JSON_RESULTS\n")
    if p.stderr.strip():
        sys.stderr.write(p.stderr.strip()[-300:] + "\n")
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--journal", action="append", required=True, type=Path)
    ap.add_argument("--analysis-root", type=Path, default=Path("reports/analysis"))
    ap.add_argument("--days", required=True, help="comma-separated YYYY-MM-DD list")
    ap.add_argument("--export-missing", action="store_true",
                    help="export a full-day window via export_tick_window.py when missing")
    ap.add_argument("--logs-dir", default=None,
                    help="pass-through to export_tick_window.py --logs-dir (e.g. the NTFS tick archive, read-only)")
    ap.add_argument("--window", action="append", default=[],
                    help="explicit per-day window override: --window 2026-11-30=reports/analysis/2026-11-30_1630-1905 (repeatable)")
    ap.add_argument("--k", default="1.0,1.5,2.0")
    ap.add_argument("--minutes", type=float, default=15.0)
    args = ap.parse_args()

    repo = Path(__file__).resolve().parents[1]
    sl_script = repo / "scripts" / "audit_sl_floor.py"
    gates_script = repo / "scripts" / "audit_entry_gates.py"
    exporter = repo / "scripts" / "export_tick_window.py"

    overrides = {}
    for item in args.window:
        if "=" not in item:
            print(f"[warn] bad --window (expected day=path): {item}")
            continue
        d, p = item.split("=", 1)
        overrides[d.strip()] = Path(p.strip())

    days = [d.strip() for d in args.days.split(",") if d.strip()]
    rows = []
    for day in days:
        window = overrides.get(day) or find_window(args.analysis_root, day)
        if window is None and args.export_missing:
            out = args.analysis_root / f"{day}_0000-2359"
            cmd = [sys.executable, str(exporter), "--day", day, "--from", "00:00", "--to", "23:59", "--out", str(out)]
            if args.logs_dir:
                cmd += ["--logs-dir", args.logs_dir]
            print(f"[export] {' '.join(cmd)}")
            subprocess.run(cmd, check=False)
            window = find_window(args.analysis_root, day)
        if window is None:
            print(f"[skip] {day}: no exported window under {args.analysis_root} (add --export-missing)")
            continue
        sl = run_json(sl_script, window, args.journal, ["--k", args.k, "--minutes", str(args.minutes)])
        gates = run_json(gates_script, window, args.journal, [])
        rows.append({"day": day, "window": window.name, "sl": sl or {}, "gates": gates or {}})

    hdr = f"{'day':<12}{'hard':>5}{'repl':>5}{'k1.0Δ$':>9}{'k1.5Δ$':>9}{'k2.0Δ$':>9} | {'frz_net$':>9}{'spr_net$':>9}{'combN':>6}{'comb_net$':>10}{'lostWin$':>9} | {'tickPnL$':>10}"
    print("\n" + hdr)
    print("-" * len(hdr))
    tot = {"k1.0": 0.0, "k1.5": 0.0, "k2.0": 0.0, "frz": 0.0, "spr": 0.0, "comb_n": 0,
           "comb_net": 0.0, "lost_win": 0.0, "pnl": 0.0, "hard": 0, "repl": 0}
    for r in rows:
        k = r["sl"].get("k", {})
        g = r["gates"].get("gates", {})
        k10, k15, k20 = (k.get(kk, {}).get("delta", 0.0) or 0.0 for kk in ("1.0", "1.5", "2.0"))
        frz = g.get("frozen>=3", {}).get("net_delta", 0.0) or 0.0
        spr = g.get("spread%>=0.05", {}).get("net_delta", 0.0) or 0.0
        comb = g.get("COMBINED", {})
        cn, cnet, lw = comb.get("n", 0), comb.get("net_delta", 0.0) or 0.0, comb.get("lost_winners", 0.0) or 0.0
        pnl = r["gates"].get("pnl_with_ticks", 0.0) or 0.0
        hard, repl = r["sl"].get("hard_in_window", r["sl"].get("hard_total", 0)), r["sl"].get("replayable", 0)
        print(f"{r['day']:<12}{hard:>5}{repl:>5}{k10:>9.2f}{k15:>9.2f}{k20:>9.2f} | {frz:>9.2f}{spr:>9.2f}{cn:>6}{cnet:>10.2f}{lw:>9.2f} | {pnl:>10.2f}")
        tot["k1.0"] += k10; tot["k1.5"] += k15; tot["k2.0"] += k20
        tot["frz"] += frz; tot["spr"] += spr; tot["comb_n"] += cn; tot["comb_net"] += cnet
        tot["lost_win"] += lw; tot["pnl"] += pnl; tot["hard"] += hard; tot["repl"] += repl
    print("-" * len(hdr))
    print(f"{'TOTAL':<12}{tot['hard']:>5}{tot['repl']:>5}{tot['k1.0']:>9.2f}{tot['k1.5']:>9.2f}{tot['k2.0']:>9.2f} | {tot['frz']:>9.2f}{tot['spr']:>9.2f}{tot['comb_n']:>6}{tot['comb_net']:>10.2f}{tot['lost_win']:>9.2f} | {tot['pnl']:>10.2f}")

    print("\nHow to read this:")
    print("  * G2 (stale/spread gate) is Studio-worthy only if comb_net TOTAL > 0 AND lostWin TOTAL ~ 0.")
    print("  * G1 (SL floor) is Studio-worthy only if k*Δ TOTAL > 0 on most days, not one cascade day.")
    if tot["comb_net"] > 0 and tot["lost_win"] <= 0.5:
        print("  => G2 gate: PASS on these days (still shadow-first, still your explicit go).")
    else:
        print("  => G2 gate: NOT proven yet — do not apply.")
    if tot["k1.0"] > 0 and tot["k1.5"] > 0 and tot["k2.0"] > 0:
        print("  => G1 SL floor: PASS candidate — still shadow-first.")
    else:
        print("  => G1 SL floor: NOT supported — do not apply.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
