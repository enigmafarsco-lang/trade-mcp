#!/usr/bin/env python3
"""Read-Only Real-Tick Missed-Trend Diagnostic & Medium-Wave A/B Audit (ORDERS=0).

Audits the user's REAL recorded 1-second Bid/Ask tick logs (`logs/s1_ticks_*.jsonl`) across ALL
22 Studio symbols (today + all recorded days):

  SECTION 1 — Real Trends Today: Finds every genuine 5m/15m/30m directional move (`>= 4.5x spread`
              with clean directional efficiency) and prints the EXACT mathematical reason
              current V5 (`VSNAP6=15x/60s`, `MACRO_WAVE=20x/5m`, `ZSCORE_MR=counter-trend`) skipped it.
  SECTION 2 — Crypto `SCAN 100%` Gate Diagnostic: Explains exactly which gate blocked `ETHEREUM_i`
              / `BITCOIN_i` whenever 5m move hit >= 100% of trigger (`>= 2.00` norm).
  SECTION 3 — Causal Multi-Day & Today 1-Second Real-Tick A/B Comparison (ORDERS=0):
              Compares 4 clean variants on exact real Bid/Ask ticks (keeping Gold `XAUUSD_i` untouched):
                A) BASE_V5_CURRENT   (current live setup)
                B) V5_WAVE_STD       (+ medium-TF 5m/15m/45m trend & pullback engine: 5.0x/7.5x spread)
                C) V5_WAVE_STRICT    (+ conservative medium-TF wave engine: 6.0x/9.0x spread)
                D) V5_WAVE_ACTIVE    (+ responsive medium-TF wave engine: 4.25x/6.5x spread)
  SECTION 4 — Per-Symbol Comparison Table (Base vs Best Variant) + Sample Trades Today.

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
from datetime import datetime, timezone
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
    NormalizedAllWeatherV5,
    analyze_scale_free_m1_context,
    compute_risk_parity_lot_scale,
    is_crypto_symbol,
    load_alpari_specs,
)
from trade_mcp.studio_app import write_resilient_json  # noqa: E402

VARIANTS = ("BASE_V5_CURRENT", "V5_WAVE_STD", "V5_WAVE_STRICT", "V5_WAVE_ACTIVE")


def _fmt_usd(val: float) -> str:
    return f"+${val:.2f}" if val >= 0.0 else f"-${abs(val):.2f}"


def _hms(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%H:%M")


def _day_str(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%d")


def _unpack_tick(row: Any) -> tuple[float, float, float]:
    return float(row[0]), float(row[1]), float(row[2])


def _variant_wave_cfg(variant: str) -> CryptoWaveConfig | None:
    """Return medium-timeframe 5m/15m/45m trend+pullback config for A/B testing."""
    base = CryptoWaveConfig()
    if variant == "BASE_V5_CURRENT":
        return None
    if variant == "V5_WAVE_STD":
        return replace(
            base,
            name="MED_WAVE_STD",
            # Standard 5.0x spread (5m) / 7.5x spread (15m) + 45m pullback-reclaim
            min_5m_move=2.00,
            min_15m_move=3.00,
            strong_5m_override=2.55,
        )
    if variant == "V5_WAVE_STRICT":
        return replace(
            base,
            name="MED_WAVE_STRICT",
            # Stricter 6.0x spread (5m) / 9.0x spread (15m) + tighter anti-chase
            min_5m_move=2.40,
            min_5m_eff=0.55,
            min_15m_move=3.60,
            min_15m_eff=0.48,
            strong_5m_override=3.00,
            strong_5m_override_eff=0.60,
            pb_min_wave=4.00,
        )
    if variant == "V5_WAVE_ACTIVE":
        return replace(
            base,
            name="MED_WAVE_ACTIVE",
            # Responsive 4.25x spread (5m) / 6.5x spread (15m) + earlier pullback-reclaim
            min_5m_move=1.70,
            min_5m_eff=0.50,
            min_90s_confirm=0.55,
            min_15m_range=1.80,
            min_15m_move=2.60,
            min_30m_align_5m=0.50,
            min_prior_10m_follow=0.35,
            strong_5m_override=2.20,
            strong_5m_override_eff=0.55,
            pb_min_wave=3.00,
        )
    raise ValueError(f"Unknown variant: {variant}")


def detect_missed_trends_in_segments(
    symbol: str,
    segs: list[list[Any]],
    *,
    ref_spread: float,
    target_day: str,
) -> list[dict[str, Any]]:
    """Find distinct clean 5m/15m/30m trends (`>= 4.5x ref_spread`, eff >= 0.48) on `target_day`."""
    if ref_spread <= 0.0:
        return []
    events: list[dict[str, Any]] = []
    for seg in segs:
        pts: list[tuple[float, float, float]] = []
        last_t = -1e18
        for row in seg:
            ts, bid, ask = _unpack_tick(row)
            if target_day and _day_str(ts) != target_day:
                continue
            if ts - last_t >= 15.0:
                pts.append((ts, 0.5 * (bid + ask), max(0.0, ask - bid)))
                last_t = ts
        if len(pts) < 25:
            continue

        # Precompute prefix path sum for O(1) efficiency queries
        pref_path = [0.0] * len(pts)
        for k in range(1, len(pts)):
            pref_path[k] = pref_path[k - 1] + abs(pts[k][1] - pts[k - 1][1])

        # Precompute trailing 60s and 5m moves at each 15s point in O(N)
        mv60 = [0.0] * len(pts)
        mv5m = [0.0] * len(pts)
        j60 = 0
        j5m = 0
        for k in range(len(pts)):
            tk = pts[k][0]
            while j60 < k and (tk - pts[j60][0]) > 65.0:
                j60 += 1
            while j5m < k and (tk - pts[j5m][0]) > 310.0:
                j5m += 1
            mv60[k] = abs(pts[k][1] - pts[j60][1])
            mv5m[k] = abs(pts[k][1] - pts[j5m][1])

        last_reported_ts = -1e18
        for i in range(20, len(pts)):
            t_now, p_now, sp_now = pts[i]
            if t_now - last_reported_ts < 900.0:
                continue

            best_wave: dict[str, Any] | None = None
            for win_sec, label in ((300, "5m"), (900, "15m"), (1800, "30m")):
                j = i - 1
                while j > 0 and (t_now - pts[j][0]) < win_sec:
                    j -= 1
                span = t_now - pts[j][0]
                if span < win_sec * 0.75:
                    continue
                p_start = pts[j][1]
                mv = p_now - p_start
                mult = abs(mv) / ref_spread
                if mult < 4.5:
                    continue
                path = pref_path[i] - pref_path[j]
                eff = abs(mv) / max(path, 1e-9)
                if eff < 0.48:
                    continue
                peak_60s = max(mv60[j : i + 1])
                peak_5m = max(mv5m[j : i + 1])
                cand = {
                    "symbol": symbol,
                    "window": label,
                    "start_ts": pts[j][0],
                    "end_ts": t_now,
                    "start_hm": _hms(pts[j][0]),
                    "end_hm": _hms(t_now),
                    "side": "UP" if mv > 0 else "DOWN",
                    "p_start": round(p_start, 5),
                    "p_end": round(p_now, 5),
                    "move": round(mv, 5),
                    "move_spreads": round(mult, 2),
                    "eff": round(eff, 2),
                    "peak_60s_sp": round(peak_60s / ref_spread, 2),
                    "peak_5m_sp": round(peak_5m / ref_spread, 2),
                    "live_sp_ratio": round(sp_now / ref_spread, 2),
                }
                if best_wave is None or cand["move_spreads"] > best_wave["move_spreads"]:
                    best_wave = cand

            if best_wave is not None:
                reasons: list[str] = []
                if is_crypto_symbol(symbol):
                    reasons.append("see Crypto SCAN100% gates below")
                else:
                    if best_wave["peak_60s_sp"] < 15.0:
                        reasons.append(f"60s={best_wave['peak_60s_sp']:.1f}x<15x(VSNAP6)")
                    if best_wave["peak_5m_sp"] < 20.0:
                        reasons.append(f"5m={best_wave['peak_5m_sp']:.1f}x<20x(MACRO)")
                    if best_wave["live_sp_ratio"] > 1.65:
                        reasons.append(f"spread={best_wave['live_sp_ratio']:.2f}x")
                    if not reasons:
                        reasons.append("HTF_guard_or_pullback_rule")
                best_wave["skip_reason"] = "; ".join(reasons)
                events.append(best_wave)
                last_reported_ts = t_now

    events.sort(key=lambda x: x["move_spreads"], reverse=True)
    return events


def diagnose_crypto_scan100_blocks(
    symbol: str,
    segs: list[list[Any]],
    *,
    target_day: str,
) -> dict[str, Any]:
    """Diagnose why `ETHEREUM_i` / `BITCOIN_i` hit `SCAN 100%` (`|m5| >= 2.00`) without firing."""
    cfg = CryptoWaveConfig()
    counts: dict[str, int] = {
        "scan100_ticks": 0,
        "blocked_spread": 0,
        "blocked_warmup": 0,
        "blocked_eff5": 0,
        "blocked_m90": 0,
        "blocked_edge_tol": 0,
        "blocked_m30_align": 0,
        "blocked_prior10m": 0,
        "blocked_anti_chase_60m": 0,
        "blocked_ceiling_120m": 0,
        "blocked_htf_60_120": 0,
        "passed_all_5m_gates": 0,
    }
    peak_m5_norm = 0.0
    for seg in segs:
        if len(seg) < 60:
            continue
        open_sps = sorted(
            max(0.0, _unpack_tick(t)[2] - _unpack_tick(t)[1])
            for t in seg[: min(120, len(seg))]
            if _unpack_tick(t)[2] >= _unpack_tick(t)[1] > 0.0
        )
        ref_sp = open_sps[len(open_sps) // 2] if open_sps else 0.0
        if ref_sp <= 0.0:
            continue
        pscale = max(ref_sp / GOLD_REF_SPREAD, 1e-5)
        eng = CryptoWaveEngine(cfg=cfg, initial_capital_usd=1000.0)
        for row in seg:
            ts, bid, ask = _unpack_tick(row)
            nb = bid / pscale
            na = ask / pscale
            mid = 0.5 * (nb + na)
            sp = na - nb
            eng._record_mid(ts, mid)
            if target_day and _day_str(ts) != target_day:
                continue
            now_sec = int(ts)
            now_min = now_sec // 60
            m5, span5 = eng._fast_move_span(now_sec, 300)
            m15, span15 = eng._fast_move_span(now_sec, 900)
            if abs(m5) > peak_m5_norm:
                peak_m5_norm = abs(m5)
            if abs(m5) < cfg.min_5m_move:
                continue
            counts["scan100_ticks"] += 1
            if sp > cfg.max_spread_price:
                counts["blocked_spread"] += 1
                continue
            if span15 < min(cfg.min_history_sec, 600.0) or span5 < 240:
                counts["blocked_warmup"] += 1
                continue
            m90, _ = eng._fast_move_span(now_sec, 90)
            _, eff5, _, _, _ = eng._window_stats(now_sec, 300)
            _, _, hi15, lo15, _ = eng._window_stats(now_sec, 900)
            m30, _, _, _, _, span30 = eng._min_window_ext(now_min, 30)
            m60, hi60, _, lo60, _, _ = eng._min_window_ext(now_min, 60)
            m120, hi120, hi120_min, lo120, lo120_min, _ = eng._min_window_ext(now_min, 120)
            if eff5 < cfg.min_5m_eff:
                counts["blocked_eff5"] += 1
                continue
            s = 1 if m5 > 0 else -1
            if s * m90 < cfg.min_90s_confirm:
                counts["blocked_m90"] += 1
                continue
            edge = (hi15 - mid) if s > 0 else (mid - lo15)
            if edge > cfg.breakout_ext_tol:
                counts["blocked_edge_tol"] += 1
                continue
            if span30 >= 15 and (s * m30) < cfg.min_30m_align_5m:
                counts["blocked_m30_align"] += 1
                continue
            prior_10m = m15 - m5
            if (s * prior_10m) < cfg.min_prior_10m_follow and not (
                abs(m5) >= cfg.strong_5m_override and eff5 >= cfg.strong_5m_override_eff
            ):
                counts["blocked_prior10m"] += 1
                continue
            ext60 = (mid - lo60) if s > 0 else (hi60 - mid)
            if ext60 > cfg.max_60m_extension_5m:
                counts["blocked_anti_chase_60m"] += 1
                continue
            if s > 0:
                old_c = (now_min - hi120_min) >= cfg.ceiling_120m_min_age_min
                near_c = old_c and 0.0 < (hi120 - mid) < cfg.ceiling_120m_block_dist
            else:
                old_c = (now_min - lo120_min) >= cfg.ceiling_120m_min_age_min
                near_c = old_c and 0.0 < (mid - lo120) < cfg.ceiling_120m_block_dist
            if near_c:
                counts["blocked_ceiling_120m"] += 1
                continue
            if (s * m60) <= -cfg.block_counter_60m or (s * m120) <= -cfg.block_counter_120m:
                counts["blocked_htf_60_120"] += 1
                continue
            counts["passed_all_5m_gates"] += 1
    return {"symbol": symbol, "peak_m5_norm": round(peak_m5_norm, 2), **counts}


def replay_symbol_variant(
    *,
    symbol: str,
    segs: list[list[Any]],
    spec: AlpariSymbolSpec,
    ref_spreads: dict[str, float],
    variant: str,
    risk_mult: float = 1.0,
) -> list[dict[str, Any]]:
    """Causal per-segment 1-second replay matching Studio & live runner economics."""
    custom_wave_cfg = _variant_wave_cfg(variant)
    is_gold = symbol.upper().startswith("XAUUSD")
    is_crypto = is_crypto_symbol(symbol)
    trades_out: list[dict[str, Any]] = []

    for seg in segs:
        if len(seg) < 30:
            continue
        open_spreads = sorted(
            max(0.0, _unpack_tick(t)[2] - _unpack_tick(t)[1])
            for t in seg[: min(120, len(seg))]
            if _unpack_tick(t)[2] >= _unpack_tick(t)[1] > 0.0
        )
        seg_open_sp = open_spreads[len(open_spreads) // 2] if open_spreads else 0.0
        if is_crypto and seg_open_sp > 0.0:
            ref_sp = seg_open_sp
        else:
            ref_sp = _select_live_ref_spread(symbol, ref_spreads, seg_open_sp)
        price_scale = max(ref_sp / GOLD_REF_SPREAD, 1e-5)

        t0, b0, a0 = _unpack_tick(seg[0])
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

        # Keep Gold XAUUSD_i 100% UNTOUCHED across all variants
        enable_med_wave = is_crypto or ((not is_gold) and (custom_wave_cfg is not None))
        eng = NormalizedAllWeatherV5(
            symbol=symbol,
            price_scale=price_scale,
            usd_per_price_unit=usd_per_unit,
            lot_scale=lot_scale,
            digits=spec.digits,
            initial_capital_usd=1000.0,
            engine_version="v5",
            risk_multiplier=1.0,
            allow_partial_split=allow_partial,
            enable_crypto_wave=enable_med_wave,
        )
        if enable_med_wave and custom_wave_cfg is not None and not is_gold:
            eff_mult = float(usd_per_unit) * float(price_scale) * float(lot_scale)
            cfg_copy = replace(
                custom_wave_cfg,
                multiplier=eff_mult,
                allow_partial_split=allow_partial,
                leg_lot=max(0.01, round(0.02, 2)),
            )
            eng.crypto_engine = CryptoWaveEngine(cfg=cfg_copy, initial_capital_usd=1000.0)

        m1_bars: list[list[float]] = []
        cur_min: int | None = None
        bo = bh = bl = bc = 0.0
        cur_ctx = analyze_scale_free_m1_context([])
        last_ts = t0
        last_bid = b0
        last_ask = a0

        for row in seg:
            ts, bid, ask = _unpack_tick(row)
            mid = 0.5 * (bid + ask)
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

            eng.on_tick(ts=ts, bid=bid, ask=ask, m1_context=cur_ctx)
            last_ts, last_bid, last_ask = ts, bid, ask

        eng.close_open(last_ts, last_bid, last_ask, reason="eof_seg")
        for w in eng.waves_closed:
            trades_out.append({"symbol": symbol, **w})

    return trades_out


def _process_one_symbol_worker(args_tuple: tuple[Any, ...]) -> dict[str, Any]:
    sym, segs, spec, ref_spreads, target_day, risk_mult = args_tuple
    sp_vals = [max(0.0, _unpack_tick(t)[2] - _unpack_tick(t)[1]) for t in segs[-1][:120]]
    live_sp = sorted(sp_vals)[len(sp_vals) // 2] if sp_vals else 0.0
    ref_sp = _select_live_ref_spread(sym, ref_spreads, live_sp)
    trends = detect_missed_trends_in_segments(sym, segs, ref_spread=ref_sp, target_day=target_day)
    crypto_diag = diagnose_crypto_scan100_blocks(sym, segs, target_day=target_day) if is_crypto_symbol(sym) else None

    trades_by_var: dict[str, list[dict[str, Any]]] = {}
    for var in VARIANTS:
        trades_by_var[var] = replay_symbol_variant(
            symbol=sym,
            segs=segs,
            spec=spec,
            ref_spreads=ref_spreads,
            variant=var,
            risk_mult=risk_mult,
        )
    return {
        "symbol": sym,
        "ticks": sum(len(s) for s in segs),
        "trends": trends,
        "crypto_diag": crypto_diag,
        "trades_by_var": trades_by_var,
    }


def summarize_trades(trades: list[dict[str, Any]]) -> dict[str, Any]:
    ordered = sorted(trades, key=lambda t: float(t.get("closed_at") or t.get("opened_at") or 0.0))
    eq = 0.0
    peak = 0.0
    max_dd = 0.0
    wins = 0
    losses = 0
    gw = 0.0
    gl = 0.0
    for t in ordered:
        p = float(t.get("net_pnl_usd", t.get("pnl_usd", 0.0)) or 0.0)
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
    pf = (gw / gl) if gl > 1e-9 else (99.0 if gw > 0.0 else 0.0)
    r_dd = (eq / max_dd) if max_dd > 1e-9 else (eq if eq > 0.0 else 0.0)
    return {
        "trades": n,
        "wins": wins,
        "losses": losses,
        "win_rate": round(100.0 * wins / n, 1) if n else 0.0,
        "net_pnl_usd": round(eq, 2),
        "max_dd_usd": round(max_dd, 2),
        "profit_factor": round(min(pf, 99.0), 2),
        "r_dd": round(r_dd, 2),
    }


def _make_mock_segments() -> tuple[dict[str, list[list[tuple[float, float, float]]]], str]:
    """Synthetic realistic steady 15m/30m trends (like GER40 +34 pts & NAS100 +36 pts) for offline pytest."""
    t0 = 1796032800.0  # 2026-11-30 10:00 UTC
    day = _day_str(t0)

    def _build(sp: float, drift_pts: list[tuple[int, float]]) -> list[tuple[float, float, float]]:
        out: list[tuple[float, float, float]] = []
        for idx in range(len(drift_pts) - 1):
            ta, pa = drift_pts[idx]
            tb, pb = drift_pts[idx + 1]
            steps = max(1, tb - ta)
            for s in range(steps):
                mid = pa + (pb - pa) * (s / steps) + (sp * 0.12) * math.sin((ta + s) * 0.3)
                out.append((t0 + ta + s, round(mid - sp / 2.0, 4), round(mid + sp / 2.0, 4)))
        return out

    nas_seg = _build(
        3.90,
        [
            (0, 26970.0),
            (1200, 26973.0),
            (1500, 26981.0),
            (1800, 27003.0),
            (2100, 27024.0),
            (2400, 27042.0),
            (2700, 27031.0),
            (3000, 27055.0),
            (3600, 27078.0),
            (4200, 27065.0),
        ],
    )
    ger_seg = _build(
        3.60,
        [
            (0, 25450.0),
            (1200, 25452.0),
            (1500, 25460.0),
            (1800, 25480.0),
            (2100, 25498.0),
            (2400, 25515.0),
            (2700, 25505.0),
            (3000, 25528.0),
            (3600, 25548.0),
            (4200, 25535.0),
        ],
    )
    return {"NAS100_i": [nas_seg], "GER40_i": [ger_seg]}, day


def run_audit(
    *,
    logs_dir: Path,
    target_day: str,
    risk_mult: float,
    today_only: bool = False,
    workers: int = 0,
    mock: bool = False,
    verbose: bool = True,
) -> dict[str, Any]:
    t_start = time.perf_counter()
    specs = load_alpari_specs(ROOT / "reports" / "paper_live" / "alpari_wave_symbols_scan.json")
    ref_spreads = _load_reference_spreads()

    if mock:
        segs_by_sym, target_day = _make_mock_segments()
    else:
        canon_by_safe = {re.sub(r"[^A-Za-z0-9_.-]+", "_", k): k for k in specs}
        discovered = discover_recorded_symbol_files(logs_dir)
        segs_by_sym = {}
        latest_ts = 0.0
        for raw_sym, files in sorted(discovered.items()):
            sym = canon_by_safe.get(raw_sym, raw_sym)
            segs, _stats = load_deduplicated_symbol_segments(files, gap_split_sec=120.0, dedupe_sec=0.22)
            # Strip heavy m1_ctx dicts into compact 3-tuples for low-overhead worker IPC
            valid = [
                [(float(row[0]), float(row[1]), float(row[2])) for row in s]
                for s in segs
                if len(s) >= 30
            ]
            if not valid:
                continue
            segs_by_sym[sym] = valid
            for s in valid:
                latest_ts = max(latest_ts, s[-1][0])
        if not target_day and latest_ts > 0.0:
            target_day = _day_str(latest_ts)
        if today_only and target_day:
            filtered: dict[str, list[list[Any]]] = {}
            for sym, segs in segs_by_sym.items():
                day_segs = [
                    [row for row in s if _day_str(row[0]) == target_day]
                    for s in segs
                ]
                day_segs = [s for s in day_segs if len(s) >= 30]
                if day_segs:
                    filtered[sym] = day_segs
            segs_by_sym = filtered

    tasks: list[tuple[Any, ...]] = []
    for sym, segs in sorted(segs_by_sym.items()):
        spec = specs.get(sym, AlpariSymbolSpec(sym, "OTHER", 1.0, "USD", 2))
        tasks.append((sym, segs, spec, ref_spreads, target_day, risk_mult))

    n_workers = workers if workers > 0 else min(len(tasks) or 1, max(1, min(8, os.cpu_count() or 2)))
    results_per_sym: list[dict[str, Any]] = []
    if mock or n_workers <= 1 or len(tasks) <= 1:
        for idx, t in enumerate(tasks, 1):
            r = _process_one_symbol_worker(t)
            results_per_sym.append(r)
            if verbose:
                print(f"  [{idx:2d}/{len(tasks)}] {r['symbol']:18s} ({r['ticks']:,} ticks)", flush=True)
    else:
        with concurrent.futures.ProcessPoolExecutor(max_workers=n_workers) as pool:
            futs = [pool.submit(_process_one_symbol_worker, t) for t in tasks]
            for idx, fut in enumerate(concurrent.futures.as_completed(futs), 1):
                r = fut.result()
                results_per_sym.append(r)
                if verbose:
                    print(f"  [{idx:2d}/{len(tasks)}] {r['symbol']:18s} ({r['ticks']:,} ticks)", flush=True)

    all_trends: list[dict[str, Any]] = []
    crypto_diags: list[dict[str, Any]] = []
    for r in results_per_sym:
        all_trends.extend(r["trends"])
        if r["crypto_diag"] is not None:
            crypto_diags.append(r["crypto_diag"])
    all_trends.sort(key=lambda x: x["move_spreads"], reverse=True)
    crypto_diags.sort(key=lambda x: x["symbol"])

    variant_results: dict[str, dict[str, Any]] = {}
    for var in VARIANTS:
        all_non_gold: list[dict[str, Any]] = []
        today_non_gold: list[dict[str, Any]] = []
        med_wave_only_all: list[dict[str, Any]] = []
        per_sym: dict[str, dict[str, Any]] = {}
        for r in sorted(results_per_sym, key=lambda x: x["symbol"]):
            sym = r["symbol"]
            trs = r["trades_by_var"][var]
            trs_today = [
                t
                for t in trs
                if _day_str(float(t.get("closed_at") or t.get("opened_at") or 0.0)) == target_day
            ]
            per_sym[sym] = {
                "all_days": summarize_trades(trs),
                "today": summarize_trades(trs_today),
                "today_trades": trs_today,
            }
            if not sym.upper().startswith("XAUUSD"):
                all_non_gold.extend(trs)
                today_non_gold.extend(trs_today)
                for t in trs:
                    if str(t.get("engine_label") or "") == "CRYPTO_WAVE":
                        med_wave_only_all.append(t)
        variant_results[var] = {
            "non_gold_all_days": summarize_trades(all_non_gold),
            "non_gold_today": summarize_trades(today_non_gold),
            "med_wave_only_all_days": summarize_trades(med_wave_only_all),
            "per_symbol": per_sym,
        }

    return {
        "schema": "audit_today_missed_trends_v1",
        "orders_submitted": 0,
        "elapsed_sec": round(time.perf_counter() - t_start, 2),
        "target_day": target_day,
        "today_only": today_only,
        "risk_multiplier": risk_mult,
        "symbols_count": len(results_per_sym),
        "total_ticks": sum(r["ticks"] for r in results_per_sym),
        "trends_today": all_trends[:35],
        "crypto_scan100_diag": crypto_diags,
        "variants": variant_results,
    }


def print_audit_report(rep: dict[str, Any]) -> None:
    print()
    print("=" * 118)
    print(
        f" REAL 1-SECOND TICK MISSED-TREND & MEDIUM-WAVE A/B AUDIT (ORDERS=0) | "
        f"Day={rep['target_day']} | Symbols={rep['symbols_count']} | "
        f"Ticks={rep['total_ticks']:,} | {rep['elapsed_sec']}s"
    )
    print("=" * 118)

    print(f"\n[1] REAL CLEAN TRENDS ON {rep['target_day']} (>= 4.5x spread, eff >= 0.48) & WHY CURRENT V5 SKIPPED THEM")
    print(
        f"{'SYMBOL':16s} {'TIME':11s} {'WIN':4s} {'DIR':4s} {'START -> END':21s} "
        f"{'MOVE/SP':>7s} {'EFF':>5s} {'60s/SP':>6s} {'5m/SP':>6s} {'WHY CURRENT V5 SKIPPED'}"
    )
    print("-" * 118)
    if not rep["trends_today"]:
        print("  (No >=4.5x spread trends detected on this day.)")
    for tr in rep["trends_today"][:25]:
        px_s = f"{tr['p_start']} -> {tr['p_end']}"
        print(
            f"{tr['symbol']:16s} {tr['start_hm']}-{tr['end_hm']:5s} {tr['window']:4s} {tr['side']:4s} "
            f"{px_s:21s} {tr['move_spreads']:6.1f}x {tr['eff']:5.2f} "
            f"{tr['peak_60s_sp']:5.1f}x {tr['peak_5m_sp']:5.1f}x {tr['skip_reason']}"
        )

    if rep["crypto_scan100_diag"]:
        print(f"\n[2] CRYPTO `SCAN 100%` (|5m move| >= 2.00 norm) GATE BREAKDOWN ON {rep['target_day']}")
        for d in rep["crypto_scan100_diag"]:
            print(
                f"  {d['symbol']:12s}: peak_5m={d['peak_m5_norm']:.2f} | scan100_ticks={d['scan100_ticks']} | "
                f"spread={d['blocked_spread']} eff5={d['blocked_eff5']} m90={d['blocked_m90']} "
                f"edge={d['blocked_edge_tol']} m30={d['blocked_m30_align']} prior10m={d['blocked_prior10m']} "
                f"chase60m={d['blocked_anti_chase_60m']} ceil120m={d['blocked_ceiling_120m']} "
                f"htf={d['blocked_htf_60_120']} | PASSED={d['passed_all_5m_gates']}"
            )

    print("\n[3] NON-GOLD PORTFOLIO A/B COMPARISON ON YOUR REAL 1-SECOND TICKS (Gold XAUUSD_i kept untouched)")
    print(
        f"{'VARIANT':18s} | {'TODAY TR':>8s} {'W/L':>7s} {'NET':>9s} {'DD':>7s} | "
        f"{'ALL DAYS TR':>11s} {'W/L':>8s} {'PF':>5s} {'NET USD':>9s} {'MAXDD':>7s} {'R/DD':>6s} | {'MED_WAVE ONLY':>14s}"
    )
    print("-" * 118)
    for var, vdata in rep["variants"].items():
        td = vdata["non_gold_today"]
        ad = vdata["non_gold_all_days"]
        mw = vdata["med_wave_only_all_days"]
        mw_s = f"{mw['trades']}t {_fmt_usd(mw['net_pnl_usd'])}"
        print(
            f"{var:18s} | {td['trades']:8d} {td['wins']:3d}/{td['losses']:<3d} {_fmt_usd(td['net_pnl_usd']):>9s} "
            f"${td['max_dd_usd']:6.2f} | {ad['trades']:11d} {ad['wins']:3d}/{ad['losses']:<4d} "
            f"{ad['profit_factor']:5.2f} {_fmt_usd(ad['net_pnl_usd']):>9s} ${ad['max_dd_usd']:6.2f} {ad['r_dd']:6.2f} | "
            f"{mw_s:>14s}"
        )

    best_var = max(
        ("V5_WAVE_STD", "V5_WAVE_STRICT", "V5_WAVE_ACTIVE"),
        key=lambda v: (
            rep["variants"][v]["non_gold_all_days"]["net_pnl_usd"],
            rep["variants"][v]["non_gold_all_days"]["r_dd"],
        ),
    )
    print(f"\n[4] PER-SYMBOL BREAKDOWN: BASE_V5_CURRENT vs {best_var} (ALL RECORDED DAYS)")
    print(
        f"{'SYMBOL':18s} | {'BASE TR':>7s} {'BASE NET':>9s} {'BASE DD':>8s} | "
        f"{'NEW TR':>6s} {'NEW W/L':>8s} {'NEW PF':>6s} {'NEW NET':>9s} {'NEW DD':>8s} {'DELTA':>9s}"
    )
    print("-" * 118)
    base_ps = rep["variants"]["BASE_V5_CURRENT"]["per_symbol"]
    best_ps = rep["variants"][best_var]["per_symbol"]
    rows_cmp: list[tuple[float, str]] = []
    for sym in sorted(best_ps.keys()):
        b = base_ps[sym]["all_days"]
        n = best_ps[sym]["all_days"]
        delta = round(n["net_pnl_usd"] - b["net_pnl_usd"], 2)
        if b["trades"] == 0 and n["trades"] == 0:
            continue
        rows_cmp.append((
            n["net_pnl_usd"],
            f"{sym:18s} | {b['trades']:7d} {_fmt_usd(b['net_pnl_usd']):>9s} ${b['max_dd_usd']:7.2f} | "
            f"{n['trades']:6d} {n['wins']:3d}/{n['losses']:<4d} {n['profit_factor']:6.2f} "
            f"{_fmt_usd(n['net_pnl_usd']):>9s} ${n['max_dd_usd']:7.2f} {_fmt_usd(delta):>9s}",
        ))
    for _, line in sorted(rows_cmp, key=lambda x: x[0], reverse=True):
        print(line)

    today_trades: list[dict[str, Any]] = []
    for sym, pdata in best_ps.items():
        if sym.upper().startswith("XAUUSD"):
            continue
        today_trades.extend(pdata["today_trades"])
    today_trades.sort(key=lambda t: float(t.get("closed_at") or t.get("opened_at") or 0.0))
    print(f"\n[5] SAMPLE TRADES ON {rep['target_day']} UNDER {best_var} (count={len(today_trades)})")
    for t in today_trades[:20]:
        o_hm = _hms(float(t.get("opened_at") or 0.0))
        c_hm = _hms(float(t.get("closed_at") or 0.0))
        pnl = float(t.get("net_pnl_usd", t.get("pnl_usd", 0.0)) or 0.0)
        elbl = str(t.get("trigger_mode") or t.get("engine_label") or t.get("engine") or "")
        print(
            f"  {o_hm}-{c_hm} | {t['symbol']:16s} | {str(t.get('side', '')).upper():4s} | "
            f"{t.get('avg_entry')} -> {t.get('exit_price')} | {_fmt_usd(pnl):>8s} | "
            f"{elbl} ({t.get('close_reason', t.get('exit_reason', ''))})"
        )
    print("=" * 118)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-Only Real-Tick Missed-Trend & Medium-Wave A/B Audit (ORDERS=0).")
    parser.add_argument("--day", default="", help="Target UTC day YYYY-MM-DD (defaults to latest recorded day).")
    parser.add_argument("--today-only", action="store_true", help="Replay only target day's ticks for ultra-fast check.")
    parser.add_argument("--risk-mult", type=float, default=1.0, help="Risk multiplier (default: 1.0).")
    parser.add_argument("--workers", type=int, default=0, help="Parallel worker processes (default: auto up to 8).")
    parser.add_argument("--out", default="reports/paper_live/missed_trends_audit.json", help="Output JSON report path.")
    parser.add_argument("--mock", action="store_true", help="Run synthetic offline test.")
    args = parser.parse_args(argv)

    rep = run_audit(
        logs_dir=ROOT / "logs",
        target_day=args.day.strip(),
        risk_mult=max(0.5, float(args.risk_mult)),
        today_only=bool(args.today_only),
        workers=int(args.workers),
        mock=bool(args.mock),
        verbose=True,
    )
    print_audit_report(rep)
    out_p = Path(args.out)
    if not out_p.is_absolute():
        out_p = ROOT / out_p
    saved = write_resilient_json(out_p, rep, root=ROOT)
    print(f"[SAVED] Missed-trend audit -> {saved}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
