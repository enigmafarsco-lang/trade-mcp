#!/usr/bin/env python3
"""Blazing-Fast Read-Only Medium-Wave Risk-Reward & Entry Architecture Lab (ORDERS=0).

Runs ONLY the standalone `CryptoWaveEngine` (no redundant 4x AllWeatherPaperSuite loops) across
ALL recorded 1-second Bid/Ask ticks (`logs/s1_ticks_*.jsonl`) in parallel (~20-35 seconds for
2.3M+ ticks!) to diagnose and fix the inverted Risk-Reward ratio (`AvgWin ~ $2.50 vs AvgLoss ~ $5.60`)
found in the missed-trend audit:

  0_CURRENT_280SL       : Exact current CryptoWaveConfig (SL=2.80, partial@2.00, hold=45m)
  1_TIGHT_RR_ALL        : All modes (PB+5M+15M) + Tight SL=1.60, BE@1.60, partial@3.00, loser_to=10m
  2_PB_ONLY_TIGHT       : 45m Pullback-Reclaim ONLY + SL=1.60, BE@1.60, partial@3.00, loser_to=10m
  3_PB_ONLY_STRICT      : Strong 45m Pullback ONLY (wave>=4.20) + SL=1.40, BE@1.40, partial@2.80, to=8m
  4_BREAK_8X_TIGHT      : Strong 5m/15m Breakouts ONLY (8x/12x spread) + SL=1.80, BE@1.80, partial@3.40
  5_BRIDGE_PB_PLUS_8X   : Combo (Strong PB >=10.5x + Strong Break >=8x/12x) + SL=1.60, BE@1.60, partial@3.20

Strictly read-only (`TRADE_MCP_ALLOW_TRADING=false`, `ORDERS=0`).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import math
import os
import re
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

os.environ["TRADE_MCP_ALLOW_TRADING"] = "false"
os.environ["TRADE_MCP_PAPER_TRADING"] = "false"

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from audit_multi_symbol_waves import (  # noqa: E402
    discover_recorded_symbol_files,
    load_deduplicated_symbol_segments,
)
from daytrade_multi_symbol_live import _load_reference_spreads, _select_live_ref_spread  # noqa: E402

from trade_mcp.crypto_wave_engine import CryptoWaveConfig, CryptoWaveEngine  # noqa: E402
from trade_mcp.multi_symbol_aw_v4 import (  # noqa: E402
    GOLD_REF_SL_RISK_USD,
    GOLD_REF_SPREAD,
    AlpariSymbolSpec,
    analyze_scale_free_m1_context,
    compute_risk_parity_lot_scale,
    is_crypto_symbol,
    load_alpari_specs,
)
from trade_mcp.studio_app import write_resilient_json  # noqa: E402

CORE_INDICES = {"NAS100_i", "US500_i", "GER40_i"}


def build_rr_variants() -> dict[str, CryptoWaveConfig]:
    base = CryptoWaveConfig()
    return {
        "0_CURRENT_280SL": replace(base, name="0_CURRENT_280SL"),
        "1_TIGHT_RR_ALL": replace(
            base,
            name="1_TIGHT_RR_ALL",
            min_5m_move=2.40,
            min_5m_eff=0.55,
            min_15m_move=3.60,
            min_15m_eff=0.48,
            strong_5m_override=3.00,
            strong_5m_override_eff=0.60,
            pb_min_wave=4.00,
            initial_stop_price=1.60,
            be_arm_price=1.60,
            be_lock_profit=0.25,
            partial_arm_price=3.00,
            partial_runner_sl_lock=0.80,
            trail_arm_price=2.40,
            trail_min_pullback=0.80,
            trail_max_pullback=1.40,
            trail_peak_frac=0.30,
            loser_timeout_sec=600.0,
        ),
        "2_PB_ONLY_TIGHT": replace(
            base,
            name="2_PB_ONLY_TIGHT",
            allow_pullback=True,
            allow_break_5m=False,
            allow_break_15m=False,
            pb_min_wave=3.80,
            initial_stop_price=1.60,
            be_arm_price=1.60,
            be_lock_profit=0.25,
            partial_arm_price=3.00,
            partial_runner_sl_lock=0.80,
            trail_arm_price=2.40,
            trail_min_pullback=0.80,
            trail_max_pullback=1.40,
            trail_peak_frac=0.30,
            loser_timeout_sec=600.0,
        ),
        "3_PB_ONLY_STRICT": replace(
            base,
            name="3_PB_ONLY_STRICT",
            allow_pullback=True,
            allow_break_5m=False,
            allow_break_15m=False,
            pb_min_wave=4.20,
            pb_min_retrace_abs=1.30,
            pb_min_bounce_10m=0.65,
            pb_min_3m_resume=0.75,
            initial_stop_price=1.40,
            be_arm_price=1.40,
            be_lock_profit=0.25,
            partial_arm_price=2.80,
            partial_runner_sl_lock=0.75,
            trail_arm_price=2.20,
            trail_min_pullback=0.75,
            trail_max_pullback=1.30,
            trail_peak_frac=0.28,
            loser_timeout_sec=480.0,
        ),
        "4_BREAK_8X_TIGHT": replace(
            base,
            name="4_BREAK_8X_TIGHT",
            allow_pullback=False,
            allow_break_5m=True,
            allow_break_15m=True,
            min_5m_move=3.20,          # 8.0x spread (bridges 6x noise -> 20x MACRO_WAVE)
            min_5m_eff=0.58,
            min_90s_confirm=0.85,
            min_15m_move=4.80,         # 12.0x spread
            min_15m_eff=0.52,
            min_3m_confirm=1.10,
            strong_5m_override=3.60,
            strong_5m_override_eff=0.62,
            max_60m_extension_5m=5.20,
            max_60m_extension_15m=5.60,
            initial_stop_price=1.80,
            be_arm_price=1.80,
            be_lock_profit=0.30,
            partial_arm_price=3.40,
            partial_runner_sl_lock=0.90,
            trail_arm_price=2.60,
            trail_min_pullback=0.90,
            trail_max_pullback=1.50,
            trail_peak_frac=0.30,
            loser_timeout_sec=600.0,
        ),
        "5_BRIDGE_PB_PLUS_8X": replace(
            base,
            name="5_BRIDGE_PB_PLUS_8X",
            allow_pullback=True,
            allow_break_5m=True,
            allow_break_15m=True,
            pb_min_wave=4.20,
            pb_min_retrace_abs=1.30,
            pb_min_bounce_10m=0.65,
            pb_min_3m_resume=0.75,
            min_5m_move=3.20,
            min_5m_eff=0.58,
            min_90s_confirm=0.85,
            min_15m_move=4.80,
            min_15m_eff=0.52,
            min_3m_confirm=1.10,
            strong_5m_override=3.60,
            strong_5m_override_eff=0.62,
            max_60m_extension_5m=5.20,
            max_60m_extension_15m=5.60,
            initial_stop_price=1.60,
            be_arm_price=1.60,
            be_lock_profit=0.25,
            partial_arm_price=3.20,
            partial_runner_sl_lock=0.85,
            trail_arm_price=2.40,
            trail_min_pullback=0.80,
            trail_max_pullback=1.40,
            trail_peak_frac=0.30,
            loser_timeout_sec=600.0,
        ),
        "6_NO_PARTIAL_RUN": replace(
            base,
            name="6_NO_PARTIAL_RUN",
            allow_pullback=True,
            allow_break_5m=True,
            allow_break_15m=True,
            pb_min_wave=4.00,
            min_5m_move=3.00,
            min_5m_eff=0.56,
            min_15m_move=4.50,
            min_15m_eff=0.50,
            strong_5m_override=3.40,
            strong_5m_override_eff=0.60,
            initial_stop_price=1.80,
            partial_arm_price=0.0,       # NO early 50% profit cut — let full position ride Chandelier!
            be_arm_price=1.80,
            be_lock_profit=0.30,
            trail_arm_price=2.40,
            trail_min_pullback=0.85,
            trail_max_pullback=1.45,
            trail_peak_frac=0.30,
            loser_timeout_sec=720.0,
        ),
        "7_PB_ONLY_220SL_RUN": replace(
            base,
            name="7_PB_ONLY_220SL_RUN",
            allow_pullback=True,
            allow_break_5m=False,
            allow_break_15m=False,
            pb_min_wave=4.00,
            initial_stop_price=2.20,     # balanced room vs noise, tighter than 2.80
            partial_arm_price=0.0,       # let full position run
            be_arm_price=1.80,
            be_lock_profit=0.30,
            trail_arm_price=2.50,
            trail_min_pullback=0.90,
            trail_max_pullback=1.50,
            trail_peak_frac=0.30,
            loser_timeout_sec=900.0,
        ),
    }


def _fmt_usd(val: float) -> str:
    return f"+${val:.2f}" if val >= 0.0 else f"-${abs(val):.2f}"


def replay_symbol_standalone_wave(args_tuple: tuple[Any, ...]) -> dict[str, Any]:
    sym, segs, spec, ref_spreads, risk_mult = args_tuple
    variants = build_rr_variants()
    is_crypto = is_crypto_symbol(sym)
    trades_by_var: dict[str, list[dict[str, Any]]] = {v: [] for v in variants}

    for seg in segs:
        if len(seg) < 60:
            continue
        open_sps = sorted(
            max(0.0, t[2] - t[1])
            for t in seg[: min(120, len(seg))]
            if t[2] >= t[1] > 0.0
        )
        seg_open_sp = open_sps[len(open_sps) // 2] if open_sps else 0.0
        ref_sp = seg_open_sp if (is_crypto and seg_open_sp > 0.0) else _select_live_ref_spread(sym, ref_spreads, seg_open_sp)
        price_scale = max(ref_sp / GOLD_REF_SPREAD, 1e-5)

        t0, b0, a0 = seg[0]
        mid0 = 0.5 * (b0 + a0)
        usd_per_unit = spec.usd_per_price_unit(mid0)
        lot_scale, q_vsnap_lot, _, _ = compute_risk_parity_lot_scale(
            price_scale=price_scale,
            usd_per_price_unit=usd_per_unit,
            target_vsnap_sl_usd=GOLD_REF_SL_RISK_USD * float(risk_mult),
            volume_min=spec.volume_min,
            volume_step=spec.volume_step,
        )
        allow_partial = q_vsnap_lot >= (2.0 * spec.volume_min - 1e-9)
        eff_mult = float(usd_per_unit) * float(price_scale) * float(lot_scale)

        # Build all 6 standalone CryptoWaveEngines once per segment and feed normalized ticks in ONE single pass!
        engines: dict[str, CryptoWaveEngine] = {}
        for vname, vcfg in variants.items():
            cfg_copy = replace(
                vcfg,
                multiplier=eff_mult,
                allow_partial_split=allow_partial,
                leg_lot=0.02,
            )
            engines[vname] = CryptoWaveEngine(cfg=cfg_copy, initial_capital_usd=1000.0)

        m1_bars: list[list[float]] = []
        cur_min: int | None = None
        bo = bh = bl = bc = 0.0
        cur_ctx = analyze_scale_free_m1_context([])
        last_ts = t0
        last_nb = b0 / price_scale
        last_na = a0 / price_scale

        for ts, bid, ask in seg:
            nb = bid / price_scale
            na = ask / price_scale
            mid = 0.5 * (nb + na)
            m = int(ts // 60) * 60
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

            for eng in engines.values():
                eng.on_tick(ts=ts, bid=nb, ask=na, m1_context=cur_ctx)
            last_ts, last_nb, last_na = ts, nb, na

        for vname, eng in engines.items():
            eng.close_open(last_ts, last_nb, last_na, reason="eof_seg")
            for w in eng.trades_closed:
                trades_by_var[vname].append({"symbol": sym, **w})

    return {"symbol": sym, "ticks": sum(len(s) for s in segs), "trades_by_var": trades_by_var}


def summarize(trades: list[dict[str, Any]]) -> dict[str, Any]:
    ordered = sorted(trades, key=lambda t: float(t.get("closed_at") or t.get("opened_at") or 0.0))
    eq = peak = max_dd = gw = gl = 0.0
    wins = losses = 0
    for t in ordered:
        p = float(t.get("net_pnl_usd", 0.0) or 0.0)
        eq += p
        if eq > peak:
            peak = eq
        dd = peak - eq
        if dd > max_dd:
            max_dd = dd
        if p > 0.0:
            wins += 1
            gw += p
        else:
            losses += 1
            gl += abs(p)
    n = wins + losses
    avg_w = (gw / wins) if wins else 0.0
    avg_l = (gl / losses) if losses else 0.0
    rr = (avg_w / avg_l) if avg_l > 1e-9 else (9.99 if avg_w > 0.0 else 0.0)
    pf = (gw / gl) if gl > 1e-9 else (99.0 if gw > 0.0 else 0.0)
    r_dd = (eq / max_dd) if max_dd > 1e-9 else (eq if eq > 0.0 else 0.0)
    return {
        "trades": n,
        "wins": wins,
        "losses": losses,
        "win_rate": round(100.0 * wins / n, 1) if n else 0.0,
        "avg_win": round(avg_w, 2),
        "avg_loss": round(avg_l, 2),
        "rr": round(min(rr, 9.99), 2),
        "pf": round(min(pf, 99.0), 2),
        "net_usd": round(eq, 2),
        "max_dd": round(max_dd, 2),
        "r_dd": round(r_dd, 2),
    }


def _make_mock_segments() -> dict[str, list[list[tuple[float, float, float]]]]:
    t0 = 1796032800.0

    def _build(sp: float, pts: list[tuple[int, float]]) -> list[tuple[float, float, float]]:
        out: list[tuple[float, float, float]] = []
        for i in range(len(pts) - 1):
            ta, pa = pts[i]
            tb, pb = pts[i + 1]
            steps = max(1, tb - ta)
            for s in range(steps):
                mid = pa + (pb - pa) * (s / steps) + (sp * 0.1) * math.sin((ta + s) * 0.25)
                out.append((t0 + ta + s, round(mid - sp / 2.0, 4), round(mid + sp / 2.0, 4)))
        return out

    # Impulse wave + 38% pullback + clean continuation rally
    nas = _build(
        3.90,
        [
            (0, 26970.0),
            (900, 26972.0),
            (1500, 27018.0),   # +46 pts (+11.8x spread) impulse
            (2100, 27000.0),   # -18 pts (39% pullback)
            (2400, 27016.0),   # reclaim -> triggers CRYPTO_PB
            (3300, 27072.0),   # +56 pts continuation winner!
            (3900, 27058.0),
        ],
    )
    return {"NAS100_i": [nas]}


def run_rr_lab(
    *,
    logs_dir: Path,
    risk_mult: float = 1.0,
    workers: int = 0,
    mock: bool = False,
    verbose: bool = True,
) -> dict[str, Any]:
    t_start = time.perf_counter()
    specs = load_alpari_specs(ROOT / "reports" / "paper_live" / "alpari_wave_symbols_scan.json")
    ref_spreads = _load_reference_spreads()

    if mock:
        segs_by_sym = _make_mock_segments()
    else:
        canon_by_safe = {re.sub(r"[^A-Za-z0-9_.-]+", "_", k): k for k in specs}
        discovered = discover_recorded_symbol_files(logs_dir)
        segs_by_sym = {}
        for raw_sym, files in sorted(discovered.items()):
            sym = canon_by_safe.get(raw_sym, raw_sym)
            segs, _stats = load_deduplicated_symbol_segments(files, gap_split_sec=120.0, dedupe_sec=0.22)
            valid = [
                [(float(row[0]), float(row[1]), float(row[2])) for row in s]
                for s in segs
                if len(s) >= 60
            ]
            if valid:
                segs_by_sym[sym] = valid

    tasks = [
        (sym, segs, specs.get(sym, AlpariSymbolSpec(sym, "OTHER", 1.0, "USD", 2)), ref_spreads, risk_mult)
        for sym, segs in sorted(segs_by_sym.items())
    ]
    n_workers = workers if workers > 0 else min(len(tasks) or 1, max(1, min(8, os.cpu_count() or 2)))
    results: list[dict[str, Any]] = []
    if mock or n_workers <= 1 or len(tasks) <= 1:
        for idx, t in enumerate(tasks, 1):
            r = replay_symbol_standalone_wave(t)
            results.append(r)
            if verbose:
                print(f"  [{idx:2d}/{len(tasks)}] {r['symbol']:18s} ({r['ticks']:,} ticks)", flush=True)
    else:
        with concurrent.futures.ProcessPoolExecutor(max_workers=n_workers) as pool:
            futs = [pool.submit(replay_symbol_standalone_wave, t) for t in tasks]
            for idx, fut in enumerate(concurrent.futures.as_completed(futs), 1):
                r = fut.result()
                results.append(r)
                if verbose:
                    print(f"  [{idx:2d}/{len(tasks)}] {r['symbol']:18s} ({r['ticks']:,} ticks)", flush=True)

    vnames = list(build_rr_variants().keys())
    summary_by_var: dict[str, dict[str, Any]] = {}
    for v in vnames:
        non_gold_non_crypto: list[dict[str, Any]] = []
        core_idx: list[dict[str, Any]] = []
        crypto_trs: list[dict[str, Any]] = []
        gold_trs: list[dict[str, Any]] = []
        by_mode: dict[str, list[dict[str, Any]]] = {}
        per_sym: dict[str, dict[str, Any]] = {}
        for r in sorted(results, key=lambda x: x["symbol"]):
            sym = r["symbol"]
            trs = r["trades_by_var"][v]
            per_sym[sym] = summarize(trs)
            if sym.upper().startswith("XAUUSD"):
                gold_trs.extend(trs)
            elif is_crypto_symbol(sym):
                crypto_trs.extend(trs)
            else:
                non_gold_non_crypto.extend(trs)
                if sym in CORE_INDICES:
                    core_idx.extend(trs)
                for t in trs:
                    m = str(t.get("trigger_mode") or "OTHER")
                    by_mode.setdefault(m, []).append(t)
        summary_by_var[v] = {
            "non_gold_non_crypto": summarize(non_gold_non_crypto),
            "core_indices": summarize(core_idx),
            "crypto": summarize(crypto_trs),
            "gold_info_only": summarize(gold_trs),
            "by_mode_non_crypto": {m: summarize(lst) for m, lst in sorted(by_mode.items())},
            "per_symbol": per_sym,
        }

    return {
        "schema": "audit_wave_rr_lab_v1",
        "orders_submitted": 0,
        "elapsed_sec": round(time.perf_counter() - t_start, 2),
        "symbols_count": len(results),
        "total_ticks": sum(r["ticks"] for r in results),
        "variants": summary_by_var,
    }


def print_rr_report(rep: dict[str, Any]) -> None:
    print()
    print("=" * 122)
    print(
        f" STANDALONE MEDIUM-WAVE RISK-REWARD LAB (ORDERS=0) | "
        f"Symbols={rep['symbols_count']} | Ticks={rep['total_ticks']:,} | {rep['elapsed_sec']}s"
    )
    print("=" * 122)

    def _tbl(title: str, bucket: str) -> None:
        print(f"\n{title}")
        print(
            f"{'VARIANT':22s} | {'TR':>4s} {'W/L':>8s} {'WR%':>5s} | "
            f"{'AVG W':>6s} {'AVG L':>6s} {'R:R':>5s} | {'PF':>5s} {'NET USD':>9s} {'MAXDD':>7s} {'R/DD':>6s}"
        )
        print("-" * 122)
        for v, vdata in rep["variants"].items():
            s = vdata[bucket]
            print(
                f"{v:22s} | {s['trades']:4d} {s['wins']:3d}/{s['losses']:<4d} {s['win_rate']:5.1f} | "
                f"${s['avg_win']:5.2f} ${s['avg_loss']:5.2f} {s['rr']:5.2f} | "
                f"{s['pf']:5.2f} {_fmt_usd(s['net_usd']):>9s} ${s['max_dd']:6.2f} {s['r_dd']:6.2f}"
            )

    _tbl("[1] ALL NON-GOLD, NON-CRYPTO SYMBOLS (NAS100, US500, GER40, US30, XAG, WTI, CRUDEF7, FX...)", "non_gold_non_crypto")
    _tbl("[2] CORE INDICES ONLY (NAS100_i + US500_i + GER40_i)", "core_indices")
    _tbl("[3] CRYPTO ONLY (BITCOIN_i + ETHEREUM_i)", "crypto")

    # Best variant on non_gold_non_crypto
    best_v = max(
        rep["variants"].keys(),
        key=lambda v: (
            rep["variants"][v]["non_gold_non_crypto"]["net_usd"],
            rep["variants"][v]["non_gold_non_crypto"]["pf"],
        ),
    )
    print("\n[4A] TRIGGER-MODE BREAKDOWN ON NON-CRYPTO UNDER 0_CURRENT_280SL (shows which mode bleeds)")
    for mode, ms in rep["variants"]["0_CURRENT_280SL"]["by_mode_non_crypto"].items():
        print(
            f"  {mode:18s}: {ms['trades']:3d} tr ({ms['wins']}W/{ms['losses']}L, {ms['win_rate']:4.1f}%) | "
            f"AvgW=${ms['avg_win']:.2f} AvgL=${ms['avg_loss']:.2f} R:R={ms['rr']:.2f} | "
            f"PF={ms['pf']:.2f} Net={_fmt_usd(ms['net_usd'])} DD=${ms['max_dd']:.2f}"
        )
    if best_v != "0_CURRENT_280SL":
        print(f"\n[4B] TRIGGER-MODE BREAKDOWN ON NON-CRYPTO UNDER {best_v}")
        for mode, ms in rep["variants"][best_v]["by_mode_non_crypto"].items():
            print(
                f"  {mode:18s}: {ms['trades']:3d} tr ({ms['wins']}W/{ms['losses']}L, {ms['win_rate']:4.1f}%) | "
                f"AvgW=${ms['avg_win']:.2f} AvgL=${ms['avg_loss']:.2f} R:R={ms['rr']:.2f} | "
                f"PF={ms['pf']:.2f} Net={_fmt_usd(ms['net_usd'])} DD=${ms['max_dd']:.2f}"
            )

    print(f"\n[5] PER-SYMBOL BREAKDOWN: 0_CURRENT_280SL vs {best_v}")
    print(
        f"{'SYMBOL':18s} | {'OLD TR':>6s} {'OLD NET':>9s} {'OLD PF':>6s} | "
        f"{'NEW TR':>6s} {'W/L':>8s} {'WR%':>5s} {'R:R':>5s} {'PF':>5s} {'NEW NET':>9s} {'NEW DD':>7s} {'DELTA':>9s}"
    )
    print("-" * 122)
    old_ps = rep["variants"]["0_CURRENT_280SL"]["per_symbol"]
    new_ps = rep["variants"][best_v]["per_symbol"]
    rows: list[tuple[float, str]] = []
    for sym in sorted(new_ps.keys()):
        o = old_ps[sym]
        n = new_ps[sym]
        if o["trades"] == 0 and n["trades"] == 0:
            continue
        delta = round(n["net_usd"] - o["net_usd"], 2)
        rows.append((
            n["net_usd"],
            f"{sym:18s} | {o['trades']:6d} {_fmt_usd(o['net_usd']):>9s} {o['pf']:6.2f} | "
            f"{n['trades']:6d} {n['wins']:3d}/{n['losses']:<4d} {n['win_rate']:5.1f} {n['rr']:5.2f} "
            f"{n['pf']:5.2f} {_fmt_usd(n['net_usd']):>9s} ${n['max_dd']:6.2f} {_fmt_usd(delta):>9s}",
        ))
    for _, line in sorted(rows, key=lambda x: x[0], reverse=True):
        print(line)
    print("=" * 122)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fast Read-Only Medium-Wave R:R Lab (ORDERS=0).")
    parser.add_argument("--risk-mult", type=float, default=1.0)
    parser.add_argument("--workers", type=int, default=0)
    parser.add_argument("--out", default="reports/paper_live/wave_rr_lab.json")
    parser.add_argument("--mock", action="store_true")
    args = parser.parse_args(argv)

    rep = run_rr_lab(
        logs_dir=ROOT / "logs",
        risk_mult=max(0.5, float(args.risk_mult)),
        workers=int(args.workers),
        mock=bool(args.mock),
        verbose=True,
    )
    print_rr_report(rep)
    out_p = Path(args.out)
    if not out_p.is_absolute():
        out_p = ROOT / out_p
    saved = write_resilient_json(out_p, rep, root=ROOT)
    print(f"[SAVED] Wave R:R Lab -> {saved}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
