#!/usr/bin/env python3
"""Per-example scorecard for the M5 counter-trend bug — NOT a pooled study.

Replays the EXACT second-tick files the user's flagged trades came from, with a
chained (warm-start) engine across all available days of the symbol, and the SAME
M1 analyzer that each live path uses (gold -> analyze_m1_sr_context, everything
else -> analyze_scale_free_m1_context). Reports every arm on the named examples:

  GOLD_1055  XAUUSD_i 2026-12-01 BUY 10:55 (hard_sl -$6.33)   [user report]
  US30_1000  US30_i    2026-12-01 BUY 10:00 (hard_sl -$5.85)   [user report]
  NAS_2210   NAS100_i  2026-11-30 SELL 22:10 (MFE +9.1 -> -$5.69 hard_sl)
  NAS_0425   NAS100_i  2026-12-01 BUY 04:25 (MFE +124 -> +$5.50/+61.1)
  NAS_1910   NAS100_i  2026-11-30 BUY 19:10 (trail_sl +3.20; gave back +88)

Arms (all strictly causal, same tick stream):
  S_OLD  deployed behaviour (M1 flags off)
  S_EXIT immediate M1 counter-exit (v1 attempt; shown for honesty)
  S_LOCK immediate M1 counter-exit + re-entry LOCKOUT until M1 bias realigns
  S_VETO entry veto only (block entries when M1 bias is opposite)
  S_FIX  S_LOCK + S_VETO (full candidate)
  S_FIXB S_FIX + partial bank: exit a winner when M1 bias flips against you
         AND unrealized >= +0.5 x atr_entry at a closed M5 bar
  T_IMP_45  T_IMP_CUT but only inside the first 45 minutes of the basket
         (NAS_0425 tick-verdict: unwindowed cut fired at minute 69 and would
         have turned a +5.50$ winner into -1.81$; unvalidated hypothesis)
  MS_EXIT   M1 fast-slope guard, loser arm only (third outside reviewer 2026-12-01/02):
            on a CLOSED M1 bar, if the fast 3-close OLS slope in M1-ATR units is against
            the position AND the position is down >= 0.30x its INITIAL stop distance ->
            close (reason m1_slope_exit). No tuning allowed; see §17 of the evidence pack.
  MS_BANK   Same fast slope, winner arm only: peak >= 1.0 x ATR(entry) AND gave back >= 35%
            of the peak -> close (m1_slope_bank). Suspect a-priori (TSLOPE died here).
  MS_VETO   Entry arm only: no NEW basket while the fast slope is against its side.
  MS_ALL    All three together (exit + bank + entry veto).
            All four arms are default-off audit arms; the engine never carries the code.
  AR1_E     ENTRY filter (outside reviewer 2026-12-02 follow-up, ONE statistic only):
            lag-1 autocorrelation of M1 log returns on trailing CLOSED 1-minute bars
            (need >= 60 returns; fail-open allow on thin history). A-priori threshold
            tau = 2/sqrt(N) (two-sided 5% under an iid null; N = #returns used, cap 60).
            Rule (chosen on theory, NOT on freeze fit): veto ALL new baskets only while
            rho_1 < -tau (significantly mean-reverting microstructure — the chop regime
            where trend-pullback entries are known to bleed). rho_1 >= -tau -> allow.
            One statistic, one threshold, one run on the freeze, suggestive-only.
            Vetoes are counted (ms_stats.vetoes). NEVER deployed without OOS + owner YES.
  TSLOPE    early EXIT when a rolling 30-sample (10s mid) OLS slope t-value
         flips hard against the position AND total 5-minute drift <= -0.25R
         AND unrealized gain <= -0.35R. Default-OFF audit arm (2026-12-01,
         from an outside research pass: "Trend Scanning"). NOT validated —
         honest caveats: thresholds were picked a-priori by that pass and
         its quick 5-trade table was hindsight-selected; its reported
         "t=5.87" figure was later clarified by the reviewer itself to be a
         DOLLAR loss, not a t-value, so no t-vs-bar reading survives;
         t is a uniformity score, NOT a probability (prices autocorrelate);
         CUSUM was a no-op and is not implemented. The window here is a GLOBAL
         rolling one (warm BEFORE entries, unlike the quick test) and the exit
         closes INSIDE the causal stream, so re-entries are counted.
         Kaminski & Lo, "When Do Stop-Loss Rules Stop Losses?" (daily data —
         only a warning for scalps): stop-loss helps under trending returns,
         hurts under mean-reversion. Gate unchanged: 11-26/11-27 must not go
         negative and 12-01 must not worsen, else the arm is rejected.
         RESULT (user's merged-log run, 2026-12-01): REJECTED — ALL delta
         -69.22$; 11-27 XAU +91.51->+45.78, US30 +22.75->-2.36 (negative);
         12-01 NAS worse. Do not re-tune on seen data; fresh OOS + owner YES.

Per-trade audit: --trade-table prints EVERY replay trade per arm/symbol grouped by
UTC day with per-day subtotals (جدول معامله‌به‌معامله) — for old-vs-new line-by-line review.

stdout only. Usage:
    PYTHONPATH=src python3 scripts/audit_m1_slope_examples.py \
        --logs-dir /media/joshua/SATA500/Trade/trade-mcp/logs ~/trade-mcp-live/logs \
        --symbols XAUUSD_i US30_i NAS100_i

Accepts MULTIPLE --logs-dir values; merges full-day AND timestamped segment
files (s1_ticks_XAUUSD_i_20261127T122420Z.jsonl), drops exact-duplicate ticks
from overlapping recorders, and warm-starts one continuous engine across all
days (per_day buckets by UTC date). Weekend 0-byte/stub files are skipped.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from trade_mcp.m1_momentum import clean_ohlcv_bars  # noqa: E402
from trade_mcp.multi_symbol_aw_v4 import DEFAULT_ALPARI_SPECS, analyze_scale_free_m1_context  # noqa: E402
from trade_mcp.m5_candle_trend_engine import (  # noqa: E402
    M5CandleTrendEngine,
    build_m5_pullback_config,
)
from trade_mcp.s1_velocity_surfer import analyze_m1_sr_context  # noqa: E402

TICK_GLOB = "logs"  # not used directly; discovery via glob below

EXAMPLES: dict[str, tuple[str, str, float, str]] = {
    "GOLD_1055": ("XAUUSD_i", "2026-12-01", 10 * 3600 + 55 * 60, "buy"),
    "US30_1000": ("US30_i", "2026-12-01", 10 * 3600 + 0 * 60, "buy"),
    "NAS_2210": ("NAS100_i", "2026-11-30", 22 * 3600 + 10 * 60, "sell"),
    "NAS_0425": ("NAS100_i", "2026-12-01", 4 * 3600 + 25 * 60, "buy"),
    "NAS_1910": ("NAS100_i", "2026-11-30", 19 * 3600 + 10 * 60, "buy"),
}


FILE_RX = None  # built lazily in discover()


def discover(logs_dirs: list[Path], symbol: str) -> list[Path]:
    """Find every tick file for the symbol across all logs dirs.

    Handles BOTH naming styles produced by the recorder:
      s1_ticks_XAUUSD_i_20261126.jsonl            (full-day capture)
      s1_ticks_XAUUSD_i_20261127T122420Z.jsonl    (timestamped segment, often
                                                    overlapping — merged by ts)
    """
    import re
    rx = re.compile(rf"^s1_ticks_{re.escape(symbol)}_(\d{{8}})(T\d{{6}}Z)?\.jsonl$")
    seen: dict[str, tuple[Path, int]] = {}
    skipped: list[tuple[str, Path, int]] = []
    for logs_dir in logs_dirs:
        if not logs_dir.is_dir():
            print(f"هشدار: پوشهٔ لاگ پیدا نشد: {logs_dir}")
            continue
        for f in logs_dir.glob(f"s1_ticks_{symbol}_*.jsonl"):
            m = rx.match(f.name)
            if not m:
                continue
            try:
                size = f.stat().st_size
            except OSError:
                continue
            if size < 2048:  # skip 0-byte / stub weekend files
                continue
            prev = seen.get(f.name)
            if prev is None or size > prev[1]:
                if prev is not None:
                    skipped.append((f.name, prev[0], prev[1]))
                seen[f.name] = (f, size)
            else:
                skipped.append((f.name, f, size))
    for name, f, size in skipped:
        print(f"    (نسخهٔ کوچک‌تر همان فایل نادیده گرفته شد: {f}  {size/1e6:.1f} MB)")
    return sorted((v[0] for v in seen.values()), key=lambda p: p.name)


def load_ticks(files: list[Path]) -> list[tuple[float, float, float]]:
    raw: list[tuple[float, float, float]] = []
    for file in files:
        with file.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                s = line.strip()
                if not s:
                    continue
                try:
                    row = json.loads(s)
                    ts = float(row["ts"]); bid = float(row["bid"]); ask = float(row["ask"])
                except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                    continue
                if ts > 0 and bid > 0 and ask >= bid:
                    raw.append((ts, bid, ask))
    raw.sort(key=lambda t: t[0])
    # drop exact duplicates produced by overlapping recorder segments
    merged: list[tuple[float, float, float]] = []
    prev: tuple[float, float, float] | None = None
    for item in raw:
        key = (round(item[0], 2), item[1], item[2])
        if prev is not None and (round(prev[0], 2), prev[1], prev[2]) == key:
            continue
        merged.append(item)
        prev = item
    return merged


def build_engine(symbol: str, mid_px: float, rm: float) -> M5CandleTrendEngine:
    if symbol.upper().startswith("XAUUSD"):
        cfg = build_m5_pullback_config(symbol=symbol, usd_per_price_unit=100.0,
                                       volume_min=0.01, volume_step=0.01, digits=2,
                                       risk_multiplier=rm, active_server_hours=None)
    elif symbol in DEFAULT_ALPARI_SPECS:
        spec = DEFAULT_ALPARI_SPECS[symbol]
        cfg = build_m5_pullback_config(symbol=symbol,
                                       usd_per_price_unit=spec.usd_per_price_unit(mid_px),
                                       volume_min=spec.volume_min, volume_step=spec.volume_step,
                                       digits=int(spec.digits), risk_multiplier=rm,
                                       active_server_hours=None)
    else:
        cfg = build_m5_pullback_config(symbol=symbol, usd_per_price_unit=1.0,
                                       volume_min=0.01, volume_step=0.01, digits=2,
                                       risk_multiplier=rm, active_server_hours=None)
    return M5CandleTrendEngine(cfg=cfg, initial_capital_usd=1000.0)


def make_m1_ctx_fn(symbol: str) -> Callable[[list[list[float]], float], dict[str, Any]]:
    if symbol.upper().startswith("XAUUSD"):
        return lambda bars, ts: analyze_m1_sr_context(bars, server_now_ts=ts)
    return lambda bars, ts: analyze_scale_free_m1_context(bars, server_now_ts=ts)


def _slope_t(window: list[float]) -> tuple[float, float]:
    """OLS slope (per sample) and t-value of that slope over `window`.
    t is a uniformity score, not a statistical probability."""
    n = len(window)
    mx = (n - 1) / 2.0
    my = sum(window) / n
    sxx = sum((i - mx) ** 2 for i in range(n))
    b = sum((i - mx) * (y - my) for i, y in enumerate(window)) / sxx
    sse = sum((y - my - b * (i - mx)) ** 2 for i, y in enumerate(window))
    t = b / math.sqrt(sse / (n - 2) / sxx) if sse > 0 else 0.0
    return b, t


def ms_state(bars: list[list[float]], spread: float, run_need: int = 2, thr: float = 0.30) -> dict[str, Any]:
    """Third-reviewer fast slope from CLOSED M1 bars: OLS slope of last 3 closes (= (c2-c0)/2)
    in M1-ATR units (14-bar mean h-l, floored at 2x spread) + run of consecutive lower/higher
    closes. fail-open (dir 0) on thin history. Strictly causal."""
    if len(bars) < 4:
        return {"dir": 0, "slope_atr": 0.0, "run_dn": 0, "run_up": 0}
    closes = [float(b[4]) for b in bars]
    win = bars[-14:]
    atr_m1 = sum(float(b[2]) - float(b[3]) for b in win) / len(win)
    atr_m1 = max(atr_m1, 2.0 * float(spread), 1e-9)
    slope = (closes[-1] - closes[-3]) / 2.0
    s_atr = slope / atr_m1
    run_dn = run_up = 0
    for i in range(len(closes) - 1, 0, -1):
        if closes[i] < closes[i - 1]:
            if run_up:
                break
            run_dn += 1
        elif closes[i] > closes[i - 1]:
            if run_dn:
                break
            run_up += 1
        else:
            break
    need = max(1, int(run_need))
    d = 0
    if run_dn >= need and s_atr <= -thr:
        d = -1
    elif run_up >= need and s_atr >= thr:
        d = 1
    return {"dir": d, "slope_atr": round(s_atr, 4), "run_dn": run_dn, "run_up": run_up}


def ms_against(side: str, state: dict[str, Any]) -> bool:
    d = int((state or {}).get("dir", 0))
    return (d < 0) if side == "buy" else (d > 0)


def ms_close_reason(eng, bars: list[list[float]], state: dict[str, Any],
                    sl_track: dict[int, tuple[float, float]], mode: str,
                    bid: float, ask: float) -> str | None:
    """Evaluate the exit/bank condition for the OPEN basket on an M1 bar close.

    mode: 'exit' (loser cut at loss >= 0.30 x INITIAL stop distance),
          'bank' (winner bank at peak >= 1.0 x ATR(entry) with >= 35% giveback).
    Only judges on M1 bars that formed at/after the entry minute."""
    b = eng.basket
    if b is None or not state:
        return None
    side = str(b.get("side"))
    if not ms_against(side, state):
        return None
    entry_min = (int(float(b.get("opened_at", 0.0))) // 60) * 60
    bars_since = sum(1 for m in bars if float(m[0]) >= entry_min)
    if bars_since < 2:
        return None
    sgn = 1.0 if side == "buy" else -1.0
    avg = float(b["avg_entry"])
    mark = bid if side == "buy" else ask
    fav_now = (mark - avg) * sgn
    peak = (float(b.get("best_px", avg)) - avg) * sgn
    atr_e = float(b.get("atr_entry") or 0.0)
    wid = int(b.get("wave_id", -1))
    track = sl_track.get(wid)
    if track is not None and abs(float(track[1]) - float(b.get("opened_at", 0.0))) <= 1e-6:
        sl_dist = float(track[0])
    else:  # fresh_per_day reuses wave ids — distrust them, fall back to ATR-based SL
        sl_dist = atr_e * float(eng.cfg.sl_atr_mult) if atr_e > 0 else 0.0
    if mode == "exit":
        if fav_now < 0.0 and sl_dist > 0.0 and -fav_now >= 0.30 * sl_dist:
            return "m1_slope_exit"
        return None
    # bank
    if fav_now >= 0.0 and atr_e > 0.0 and peak >= 1.0 * atr_e:
        if (peak - fav_now) >= 0.35 * peak:
            return "m1_slope_bank"
    return None


def ar1_autocorr(bars: list[list[float]]) -> tuple[float | None, int]:
    """lag-1 autocorrelation of M1 log returns over the trailing CLOSED bars.

    Needs >= 61 closes (>= 60 returns); returns (rho1, n_returns_used).
    None on thin/impossible history (caller = fail-open, allow entries)."""
    closes = [float(b[4]) for b in bars]
    rets: list[float] = []
    for i in range(1, len(closes)):
        c0, c1 = closes[i - 1], closes[i]
        if c0 > 0.0 and c1 > 0.0:
            rets.append(math.log(c1 / c0))
    n = len(rets)
    if n < 60:
        return None, n
    r = rets[-60:]
    n = len(r)
    m = sum(r) / n
    num = sum((r[i] - m) * (r[i + 1] - m) for i in range(n - 1))
    den = sum((x - m) ** 2 for x in r)
    if den <= 0.0:
        return None, n
    return num / den, n


def arm_flags(arm: str) -> dict[str, object]:
    """Flag overrides per arm. Engine defaults are now all-off, so S_OLD = {}.

    S_* = raw counter-bias guards (documented, known weak/harmful).
    T_* = new 3-bar impulse guards (gold review 2026-12-01)."""
    return {
        "S_OLD": {},
        "S_EXIT": {"m1_counter_exit": True},
        "S_LOCK": {"m1_counter_exit": True, "_lockout": True},
        "S_VETO": {"m1_counter_veto": True},
        "S_FIX": {"m1_counter_veto": True, "m1_counter_exit": True, "_lockout": True},
        "S_FIXB": {"m1_counter_veto": True, "m1_counter_exit": True, "_bank": True},
        "T_IMP_ENTRY": {"m1_impulse_veto": True},
        "T_IMP_CUT": {"m1_impulse_exit": True},
        "T_IMP_BOTH": {"m1_impulse_veto": True, "m1_impulse_exit": True},
        "T_IMP_45": {"m1_impulse_exit": True, "_max_min": 45.0},
        # --- item 6 (BE/trail A/B, 2026-12-01): numeric engine-cfg overrides ---
        "BE_ARM_10": {"_cfg": {"be_arm_atr": 1.0}},
        "BE_ARM_20": {"_cfg": {"be_arm_atr": 2.0}},
        "BE_LOCK_00": {"_cfg": {"be_lock_atr": 0.0}},
        "BE_LOCK_05": {"_cfg": {"be_lock_atr": 0.5}},
        "TR_ARM_16": {"_cfg": {"trail_arm_atr": 1.6}},
        "TR_ARM_30": {"_cfg": {"trail_arm_atr": 3.0}},
        "TR_DST_12": {"_cfg": {"trail_dist_atr": 1.2}},
        "TR_DST_22": {"_cfg": {"trail_dist_atr": 2.2}},
        "BE_TIGHT": {"_cfg": {"be_arm_atr": 1.0, "trail_dist_atr": 1.2}},
        "TR_DST_30": {"_cfg": {"trail_dist_atr": 3.0}},
        "TR_WIDE_LATE": {"_cfg": {"trail_arm_atr": 3.0, "trail_dist_atr": 2.2}},
        # --- item 7-queue (2026-12-01 late): the two built-in reversal protections,
        #     tested as overrides. The M5 Supertrend ST exit (st_flip_exit=True) is the
        #     ONLY momentum-death exit in the live config, and it never fired on the
        #     flagged holds because st_mult=2.2 on ATR10 is slow. Test faster regimes
        #     and tighter counter-streak exits. Same gate as everything else. ---
        "STS_15": {"_cfg": {"st_mult": 1.5}},
        "STS_18": {"_cfg": {"st_mult": 1.8}},
        "ATRL_6": {"_cfg": {"atr_len": 6}},
        "CSE_3": {"_cfg": {"counter_streak_exit_bars": 3}},
        "CSE_2": {"_cfg": {"counter_streak_exit_bars": 2}},
        "CSE_4": {"_cfg": {"counter_streak_exit_bars": 4}},
        "CSE3_ATR6": {"_cfg": {"counter_streak_exit_bars": 3, "atr_len": 6}},
        # --- trend-scanning exit probe (2026-12-01 outside research pass) ---
        # NOT an engine feature: replay_symbol implements the exit inline so the
        # production engine file stays byte-identical. Default-off audit arm.
        "TSLOPE": {"_tslope": True},
        # --- third outside reviewer, M1 fast-slope guard (2026-12-02), split into 3 arms.
        #     Default-off audit arms only; engine untouched. Numbers chosen a-priori by the
        #     reviewer (run>=2 closes, |slope|>=0.30 M1-ATR, loss>=0.30 x initial SL,
        #     bank at peak>=1.0x ATR(entry) with >=35% giveback). NOT validated;
        #     gate identical to every other arm: 11-26/11-27 must not worsen and 12-01 must
        #     not worsen vs S_OLD on the FREEZE; one run, no tuning after the fact.
        "MS_EXIT": {"_ms": "exit"},
        "MS_BANK": {"_ms": "bank"},
        "MS_VETO": {"_ms": "veto"},
        "MS_ALL": {"_ms": "all"},
        # --- entry-regime probe (outside reviewer, 2026-12-02): ONE statistic,
        #     ONE a-priori threshold (tau = 2/sqrt(60) = 0.258, iid two-sided 5%),
        #     veto only on significantly NEGATIVE lag-1 autocorrelation (chop).
        #     Entry filter, NOT an exit. Suggestive-only on the (already consumed)
        #     freeze; verdict comes from fresh post-2026-12-02 data. ---
        "AR1_E": {"_ar1": True},
    }[arm]


def lockout_guard() -> Callable[[Any, str, Any, Any], bool]:
    state = {"locked": False}

    def eg(eng, side, ctx, bar):
        bias = int((ctx or {}).get("bias") or 0) if isinstance(ctx, dict) else 0
        against = (bias < 0) if side == "buy" else (bias > 0)
        if bias != 0:
            # bias realigned with (or against) the side: update lockout
            state["locked"] = against
        return state["locked"] and against

    return eg


def bank_guard() -> Callable[[Any, float, float, float, Any, Any], str | None]:
    def bx(eng, ts, bid, ask, bar, ctx):
        basket = eng.basket
        if basket is None:
            return None
        bias = int((ctx or {}).get("bias") or 0) if isinstance(ctx, dict) else 0
        against = (bias < 0) if basket["side"] == "buy" else (bias > 0)
        if not against:
            return None
        atr_e = float(basket.get("atr_entry") or 0.0)
        if atr_e <= 0.0:
            return None
        d = (float(basket["best_px"]) - float(basket["avg_entry"])) if basket["side"] == "buy" else (
            float(basket["avg_entry"]) - float(basket["best_px"]))
        # partial bank: already favorable >= +0.5 x atr at entry's metric best
        if d >= 0.5 * atr_e:
            return "m1_flip_bank"
        return None

    return bx


def _build_arm_engine(symbol: str, mid_px: float, arm: str, rm: float, ms_box: dict | None = None,
                        ms_stats: dict | None = None, ar1_box: dict | None = None,
                        ar1_stats: dict | None = None):
    eng = build_engine(symbol, mid_px, rm)
    eng.cfg.gap_reset_sec = 86400.0  # offline recorder stores CHANGED quotes only; no fake gap resets
    flags = arm_flags(arm)
    eng.cfg.m1_counter_veto = bool(flags.get("m1_counter_veto", False))
    eng.cfg.m1_counter_exit = bool(flags.get("m1_counter_exit", False))
    eng.cfg.m1_impulse_veto = bool(flags.get("m1_impulse_veto", False))
    eng.cfg.m1_impulse_exit = bool(flags.get("m1_impulse_exit", False))
    if flags.get("_lockout"):
        eng.cfg.entry_guard = lockout_guard()
    if flags.get("_bank"):
        eng.cfg.bar_exit_guard = bank_guard()
    if flags.get("_max_min") is not None:
        eng.cfg.m1_impulse_exit_max_min = float(flags["_max_min"])
    if isinstance(flags.get("_cfg"), dict):
        for k, v in flags["_cfg"].items():
            setattr(eng.cfg, str(k), float(v))
    ms_mode = flags.get("_ms")
    if ms_mode in ("veto", "all") and ms_box is not None:
        # Entry veto: block a NEW basket while the fast M1 slope is against its side.
        def _ms_veto(eng, side, ctx, bar, _box=ms_box, _stats=ms_stats):
            d = int((_box or {}).get("dir", 0))
            blocked = (d < 0) if side == "buy" else (d > 0)
            if blocked and _stats is not None:
                _stats["vetoes"] = int(_stats.get("vetoes", 0)) + 1
            return blocked
        eng.cfg.entry_guard = _ms_veto
    if flags.get("_ar1") and ar1_box is not None:
        def _ar1_veto(eng, side, ctx, bar, _box=ar1_box, _stats=ar1_stats):
            veto = bool((_box or {}).get("veto"))
            if veto and _stats is not None:
                _stats["vetoes"] = int(_stats.get("vetoes", 0)) + 1
            return veto
        eng.cfg.entry_guard = _ar1_veto
    return eng


def replay_symbol(symbol: str, files: list[Path], arm: str, rm: float, fresh_per_day: bool = False) -> dict[str, Any]:
    mid_px = 0.0
    probe = load_ticks(files)
    if probe:
        mid = 0.5 * (probe[len(probe) // 2][1] + probe[len(probe) // 2][2])
        mid_px = mid
    else:
        return {"trades": [], "per_day": {}, "total": 0.0, "ms": {"fires": 0, "pnl": 0.0, "reasons": []}}
    flags = arm_flags(arm)
    tslope_on = bool(flags.get("_tslope"))
    ms_mode = arm_flags(arm).get("_ms")
    ms_box: dict[str, Any] = {"dir": 0, "state": {"dir": 0}}
    ms_stats: dict[str, Any] = {"fires": 0, "pnl": 0.0, "reasons": [], "vetoes": 0}
    ar1_box: dict[str, Any] = {"rho": None, "n": 0, "veto": False}
    ar1_stats: dict[str, Any] = {"vetoes": 0}
    sl_track: dict[int, tuple[float, float]] = {}  # wave_id -> (initial SL dist, opened_at)
    eng = _build_arm_engine(symbol, mid_px, arm, rm, ms_box=ms_box,
                            ms_stats=ms_stats, ar1_box=ar1_box, ar1_stats=ar1_stats)

    ctx_fn = make_m1_ctx_fn(symbol)
    m1_bars: list[list[float]] = []
    cur_min = None
    bo = bh = bl = bc = 0.0
    ctx: dict[str, Any] = {"bias": 0, "label": "INSUFFICIENT_M1", "support": None, "resistance": None, "atr_m1": 0.0,
                           "pullback_resume": False, "last_close": 0.0}
    trades: list[dict] = []
    mids_window: list[float] = []
    last_sample = [0.0]
    r_track: dict[str, Any] = {"wave_id": None, "r_px": 0.0}
    last_ts, last_bid, last_ask = 0.0, mid_px, mid_px
    per_day: dict[str, float] = {}
    cur_day = None
    day_start_realized = eng.realized_pnl_usd
    for ts, bid, ask in probe:
        day_iso = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
        if cur_day is None:
            cur_day = day_iso
        elif day_iso != cur_day:
            per_day[cur_day] = round(eng.realized_pnl_usd - day_start_realized, 2)
            cur_day = day_iso
            if fresh_per_day:
                # Emulate the studio's morning restart(s): fresh engine, re-seeded
                # from the closed M1 history we already have (live seeds from MT5).
                eng = _build_arm_engine(symbol, mid_px, arm, rm, ms_box=ms_box,
                                        ms_stats=ms_stats, ar1_box=ar1_box, ar1_stats=ar1_stats)
                eng.realized_pnl_usd = 0.0
                eng.seed_m1_bars(m1_bars, server_now_ts=ts)
            day_start_realized = 0.0 if fresh_per_day else eng.realized_pnl_usd
        mid = 0.5 * (bid + ask)
        if last_ts > 0.0 and (ts - last_ts) > 300.0:
            # Recorder stores CHANGED quotes only — a >5min silence is a data/tape gap.
            # Never let an M1 «consecutive closes» run span it; restart the M1 window.
            m1_bars.clear()
            cur_min = None
            ms_box["dir"] = 0
            ms_box["state"] = {"dir": 0}
            ar1_box["rho"] = None
            ar1_box["n"] = 0
            ar1_box["veto"] = False
        m = int(ts // 60) * 60
        if cur_min is None:
            cur_min, bo, bh, bl, bc = m, mid, mid, mid, mid
        elif m != cur_min:
            m1_bars.append([float(cur_min), bo, bh, bl, bc, 1.0])
            if len(m1_bars) > 200:
                m1_bars = m1_bars[-200:]
            ctx = ctx_fn(m1_bars, ts)
            if flags.get("_ar1"):
                rho, nret = ar1_autocorr(m1_bars)
                tau = (2.0 / math.sqrt(nret)) if nret else 0.0
                ar1_box["rho"] = None if rho is None else round(rho, 4)
                ar1_box["n"] = nret
                ar1_box["veto"] = bool(rho is not None and rho < -tau)
            if ms_mode:
                ms_box["state"] = ms_state(m1_bars, spread=max(0.0, ask - bid))
                ms_box["dir"] = ms_box["state"]["dir"]
                if eng.basket is not None:
                    want = ["exit", "bank"] if ms_mode == "all" else [ms_mode]
                    for md in want:
                        if md == "veto":
                            continue
                        reason = ms_close_reason(eng, m1_bars, ms_box["state"], sl_track, md, bid, ask)
                        if reason:
                            for ev2 in eng.close_open(ts, bid, ask, reason=reason):
                                if ev2.get("type") == "CLOSE_ALL" and isinstance(ev2.get("wave"), dict):
                                    trades.append(ev2["wave"])
                                    ms_stats["fires"] += 1
                                    ms_stats["pnl"] = round(ms_stats["pnl"] + float(ev2["wave"].get("net_pnl_usd") or 0.0), 2)
                                    ms_stats["reasons"].append(reason)
                            break
            cur_min, bo, bh, bl, bc = m, mid, mid, mid, mid
        else:
            if mid > bh:
                bh = mid
            if mid < bl:
                bl = mid
            bc = mid
        for ev in eng.on_tick(ts=ts, bid=bid, ask=ask, m1_context=ctx):
            if ev.get("type") == "OPEN_L1" and ev.get("wave_id") is not None:
                try:
                    sl_track[int(ev["wave_id"])] = (abs(float(ev.get("entry", 0.0)) - float(ev.get("stop", 0.0))), float(ts))
                except (TypeError, ValueError):
                    pass
            if ev.get("type") == "CLOSE_ALL" and isinstance(ev.get("wave"), dict):
                trades.append(ev["wave"])
        if tslope_on:
            # GLOBAL rolling window (warm before entries): 30 mid samples, 10s apart.
            if ts - last_sample[0] >= 10.0:
                mids_window.append(mid)
                if len(mids_window) > 30:
                    mids_window.pop(0)
                last_sample[0] = ts
            b = eng.basket
            if b is None:
                r_track["wave_id"] = None
                r_track["r_px"] = 0.0
            else:
                if r_track["wave_id"] != b.get("wave_id"):
                    # basket just opened: capture the INITIAL stop distance (R)
                    r_track["wave_id"] = b.get("wave_id")
                    r_track["r_px"] = abs(float(b.get("avg_entry")) - float(b.get("stop")))
                r = float(r_track["r_px"])
                side = 1.0 if b.get("side") == "buy" else -1.0
                gain_px = (mid - float(b.get("avg_entry"))) * side
                if len(mids_window) >= 30 and r > 0.0:
                    slope, t_val = _slope_t(mids_window)
                    if (side * t_val <= -6.0
                            and side * slope * (len(mids_window) - 1) <= -0.25 * r
                            and gain_px <= -0.35 * r):
                        for ev in eng.close_open(ts, bid, ask, reason="tslope_exit"):
                            if ev.get("type") == "CLOSE_ALL" and isinstance(ev.get("wave"), dict):
                                trades.append(ev["wave"])
        last_ts, last_bid, last_ask = ts, bid, ask
    if eng.basket is not None:
        # eof_day close MUST happen before the final per-day flush, otherwise
        # the open-at-end-of-data trade's P&L lands in TOTAL but vanishes from
        # per_day (merged-log day sums disagreed with TOTAL by exactly that P&L).
        for ev in eng.close_open(last_ts, last_bid, last_ask, reason="eof_day"):
            if ev.get("type") == "CLOSE_ALL" and isinstance(ev.get("wave"), dict):
                w = dict(ev["wave"]); w["eof_day"] = True; trades.append(w)
    if cur_day is not None:
        per_day[cur_day] = round(eng.realized_pnl_usd - day_start_realized, 2)
    total = round(sum(per_day.values()), 2) if fresh_per_day else round(eng.realized_pnl_usd, 2)
    return {"trades": trades, "per_day": per_day, "total": total, "ms": ms_stats, "ar1": ar1_stats}


def match_example(trades: list[dict], symbol: str, day_iso: str, secs_of_day: float, side: str) -> tuple[dict | None, str]:
    """Match a flagged example. On the named day first; if absent, scan ALL
    days in the merged stream for the same UTC wall-clock time.
    Returns (trade, note) where note describes the match ('' if exact day)."""
    day0 = datetime(int(day_iso[:4]), int(day_iso[5:7]), int(day_iso[8:10]), tzinfo=timezone.utc).timestamp()
    target = day0 + secs_of_day
    best, best_dt = None, 6 * 60 + 1  # ±6 minutes
    for t in trades:
        if str(t.get("symbol")) != symbol or str(t.get("side")) != side:
            continue
        dt = abs(float(t.get("opened_at", 0.0)) - target)
        if dt < best_dt:
            best, best_dt = t, dt
    if best is not None:
        return best, ""
    best, best_dt = None, 6 * 60 + 1
    for t in trades:
        if str(t.get("symbol")) != symbol or str(t.get("side")) != side:
            continue
        ots = float(t.get("opened_at", 0.0))
        hhmm = datetime.fromtimestamp(ots, tz=timezone.utc)
        dt = abs((hhmm.hour * 3600 + hhmm.minute * 60 + hhmm.second) - secs_of_day)
        if dt < best_dt:
            best, best_dt = t, dt
    if best is not None:
        matched_day = datetime.fromtimestamp(float(best["opened_at"]), tz=timezone.utc).strftime("%Y-%m-%d")
        return best, f"روزِ مثال نبود؛ نزدیک‌ترین در {matched_day}"
    return None, ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Per-example M1 slope scorecard (user-flagged trades only).")
    ap.add_argument("--logs-dir", nargs="+", default=[str(ROOT / "logs")],
                       help="یک یا چند پوشهٔ لاگ (فایل‌های قطعه‌ای T…Z هم merge می‌شوند)")
    ap.add_argument("--symbols", nargs="*", default=["XAUUSD_i", "US30_i", "NAS100_i"])
    ap.add_argument("--risk-mult", type=float, default=1.0)
    ap.add_argument("--arms", nargs="*",
                    default=["S_OLD", "S_EXIT", "T_IMP_ENTRY", "T_IMP_CUT", "T_IMP_BOTH", "T_IMP_45", "S_FIXB"])
    ap.add_argument("--fresh-per-day", action="store_true",
                    help="emulate the studio's morning restarts: fresh engine each UTC day, re-seeded from M1 history")
    ap.add_argument("--dump-trades", metavar="SYMBOL", default=None,
                    help="print every replay trade for SYMBOL (wave, opened UTC, side, exit, pnl)")
    ap.add_argument("--trade-table", action="store_true",
                    help="print EVERY replay trade per arm/symbol grouped by UTC day with per-day subtotals (جدول معامله‌به‌معامله)")
    args = ap.parse_args(argv)

    logs_dirs = [Path(d) for d in args.logs_dir]
    files_by_symbol = {s: discover(logs_dirs, s) for s in args.symbols}
    for s, fs in files_by_symbol.items():
        print(f"{s}: {len(fs)} فایل تیک merge می‌شود:")
        for f in fs:
            print(f"    - {f.name}  ({f.stat().st_size/1e6:.1f} MB)")
    arms = args.arms

    results: dict[str, dict[str, Any]] = {}
    for arm in arms:
        results[arm] = {}
        for symbol in args.symbols:
            files = files_by_symbol[symbol]
            if not files:
                results[arm][symbol] = {"trades": [], "per_day": {}, "total": 0.0}
                continue
            results[arm][symbol] = replay_symbol(symbol, files, arm, args.risk_mult,
                                                 fresh_per_day=args.fresh_per_day)

    print("\n" + "=" * 118)
    print("EXAMPLE CHECK — معاملاتِ پرچم‌زدهٔ خودت (هر arm جدا؛ eof_day = باز ماند)")
    print("=" * 118)
    for ex_name, (symbol, day, secs, side) in EXAMPLES.items():
        if symbol not in args.symbols:
            continue
        print(f"\n--- {ex_name}  {symbol} {day} {side.upper()} ~{int(secs//3600):02d}:{int(secs%3600//60):02d} ---")
        any_hit = False
        for arm in arms:
            t, note = match_example(results[arm][symbol]["trades"], symbol, day, secs, side)
            if t is None:
                print(f"  {arm:6s}: (در این arm سیگنال متناظری نشد / زمانش فرق کرد)")
                continue
            any_hit = True
            eof = " باز ماند*" if t.get("eof_day") else ""
            note = f"  [{note}]" if note else ""
            hm = datetime.fromtimestamp(float(t["opened_at"]), tz=timezone.utc).strftime("%m-%d %H:%M:%S")
            print(f"  {arm:6s}: {str(t.get('side')).upper():4s} {hm} → {t.get('exit_reason')}{eof}  net {float(t['net_pnl_usd']):+.2f}$  (wave {t.get('wave_id')}){note}")
        if not any_hit:
            print("  (هیچ arm ای این مثال را بازتولید نکرد — state/feed متفاوت با live؛ نتیجه را پایین روزانه ببین)")

    print("\n" + "=" * 118)
    print("DAY TOTALS PER ARM (زنجیره‌ایwarm across days)")
    print("=" * 118)
    header = f"{'ARM':8s} {'SYMBOL':12s} {'روزانه':40s} {'TOTAL':>10s}"
    print(header)
    for arm in arms:
        for symbol in args.symbols:
            res = results[arm][symbol]
            days = " ".join(f"{d}:{v:+.2f}" for d, v in sorted(res["per_day"].items()))
            print(f"{arm:8s} {symbol:12s} {days:40s} {res['total']:>+10.2f}")
    if args.trade_table:
        for arm in arms:
            for symbol in args.symbols:
                tt = results[arm][symbol].get("trades", []) or []
                tt = sorted(tt, key=lambda t: float(t.get("opened_at", 0.0)))
                print("\n" + "=" * 100)
                print(f"TRADE TABLE {symbol} — arm={arm} — {len(tt)} trades (جدول معامله‌به‌معامله؛ روزها UTC)")
                print("=" * 100)
                cur_day: str | None = None
                day_sum = 0.0

                def _close_day(day: str, amount: float) -> None:
                    print(f"    Σ {day}: {amount:+.2f}$")

                for t in tt:
                    d = datetime.fromtimestamp(float(t["opened_at"]), tz=timezone.utc)
                    day = d.strftime("%Y-%m-%d")
                    if cur_day is None:
                        cur_day = day
                    elif day != cur_day:
                        _close_day(cur_day, day_sum)
                        cur_day, day_sum = day, 0.0
                    hm = d.strftime("%m-%d %H:%M")
                    day_sum += float(t.get("net_pnl_usd") or 0.0)
                    eof = " باز ماند*" if t.get("eof_day") else ""
                    print(f"  w{int(t.get('wave_id', 0)):<3d} {str(t.get('side')).upper():4s} open {hm} → {str(t.get('exit_reason')):18s} net {float(t['net_pnl_usd']):+.2f}${eof}")
                if cur_day is not None:
                    _close_day(cur_day, day_sum)

    ar1_arms = [a for a in arms if arm_flags(a).get("_ar1")]
    if ar1_arms:
        print("\n" + "=" * 100)
        print("AR1 (M1 lag-1 autocorrelation, ENTRY filter) — vetoes (یک آمار، یک آستانهٔ نظری، یک اجرا)")
        print("=" * 100)
        for arm in ar1_arms:
            for symbol in args.symbols:
                ar1 = results[arm][symbol].get("ar1", {"vetoes": 0})
                print(f"{arm:8s} {symbol:12s} vetoes={ar1.get('vetoes', 0):3d}  (قانون: rho_1 < -2/sqrt(N)، N=60، پنهان‌کردن در شمارش خروج‌ها NO)")
        print("گیت: همان §17-3 — ۱۱-۲۶/۱۱-۲۷ و ۱۲-۰۱ بدتر نشوند؛ هر نتیجه فقط suggestive (فریز مصرف‌شده)؛ قضاوت با دادهٔ تازه بعد از ۲۰۲۶-۱۲-۰۲ است.")

    if args.dump_trades:
        sym = args.dump_trades
        for arm in arms:
            trades = results[arm][sym]["trades"]
            print("\n" + "=" * 100)
            print(f"DUMP {sym} — arm={arm} — {len(trades)} trades")
            print("=" * 100)
            for t in trades:
                hm = datetime.fromtimestamp(float(t["opened_at"]), tz=timezone.utc).strftime("%m-%d %H:%M:%S")
                cm = datetime.fromtimestamp(float(t.get("closed_at", 0.0)), tz=timezone.utc).strftime("%H:%M:%S") if t.get("closed_at") else "  ?  "
                print(f"  w{int(t.get('wave_id', 0)):<3d} {str(t.get('side')):4s} open {hm} → {str(t.get('exit_reason')):18s} net {float(t['net_pnl_usd']):+.2f}$")

    ms_arms = [a for a in arms if arm_flags(a).get("_ms")]
    if ms_arms:
        print("\n" + "=" * 100)
        print("MS (M1 fast-slope guard) — fires و جمع سود/زیان معاملات بسته‌شده با گارد")
        print("=" * 100)
        for arm in ms_arms:
            for symbol in args.symbols:
                ms = results[arm][symbol].get("ms", {"fires": 0, "pnl": 0.0, "reasons": [], "vetoes": 0})
                from collections import Counter
                rc = Counter(ms.get("reasons", []))
                rc_s = ", ".join(f"{k}x{v}" for k, v in sorted(rc.items())) or "—"
                print(f"{arm:8s} {symbol:12s} fires={ms.get('fires', 0):3d}  vetoes={ms.get('vetoes', 0):3d}  Σpnl(guard-closed)={ms.get('pnl', 0.0):+.2f}$  reasons: {rc_s}")
        print("\ngate از قبل قفل‌شده (اجرا فقط روی فریز؛ بدون تنظیم بعد از دیدن عدد):")
        print("  ۱۱-۲۶ و ۱۱-۲۷ نباید بدتر شوند؛ ۱۲-۰۱ نباید بدتر شود؛ fires و جمع روزانه گزارش شود؛")
        print("  یک‌بار اجرا؛ هر نتیجه فقط شواهد است — هیچ arm بدون default-OFF engine test + walk-forward + Copy Report + «بله»ی مالک")

    if "TSLOPE" in arms:
        for symbol in args.symbols:
            tt = results["TSLOPE"][symbol]["trades"]
            fires = [t for t in tt if str(t.get("exit_reason")) == "tslope_exit"]
            tot = sum(float(t.get("net_pnl_usd") or 0.0) for t in fires)
            print(f"TSLOPE {symbol}: fires={len(fires)}  Σ pnl of tslope-closed trades={tot:+.2f}$  "
                  f"(فقط امکانی آزمایشی است؛ هیچ کدام از این‌ها بدون gate اعمال نمی‌شود)")

    print("\n* eof_day = در آخرین تیک روز بسته شد (فقط برای حساب‌داری)")
    print("قاعده: فقط وقتی مثال‌های خودت (بالا) بهتر شدند سراغ تست بیشتر می‌رویم؛ نمی‌رویم سراسری.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
