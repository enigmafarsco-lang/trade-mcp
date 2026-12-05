"""Offline A/B: replay real recorded ticks through the real engine.

Answers "what would the change have done?" BEFORE it touches the live Studio, which is
the only honest way to spend the ledger's information twice.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Works from three layouts without any PYTHONPATH chore:
#   1. inside a checkout            -> <repo>/scripts/this.py      + <repo>/src
#   2. a folder next to a `src`     -> ~/lat-audit/this.py         + ~/lat-audit/src
#   3. a folder with a `trade_mcp`  -> ~/lat-audit/this.py         + ~/lat-audit
for _cand in (ROOT / "src", ROOT):
    if (_cand / "trade_mcp" / "__init__.py").exists():
        sys.path.insert(0, str(_cand))
        break

# A/B hygiene: this script must replay a CLEAN baseline. Any risk switch left exported in
# the owner's shell (TRADE_MCP_STOP_STREAK_COUNT=4, TRADE_MCP_MAX_DAILY_LOSS_USD=50, ...)
# would silently change both arms and make the comparison mean something else. The only
# switch this script sets itself is TRADE_MCP_SL_MIN_ATR, per row.
_SCRUBBED_ENV = (
    "TRADE_MCP_SL_MIN_ATR",
    "TRADE_MCP_MAX_DAILY_LOSS_USD",
    "TRADE_MCP_STOP_STREAK_PAUSE_SEC",
    "TRADE_MCP_STOP_STREAK_COUNT",
    "TRADE_MCP_M5_RESEED_AFTER_GAP",
)


def _scrub_env() -> list[str]:
    """Delete the risk switches from this process and report what was found."""
    found = []
    for name in _SCRUBBED_ENV:
        if os.environ.pop(name, None) is not None:
            found.append(name)
    return found

from trade_mcp.multi_symbol_aw_v4 import (  # noqa: E402
    DEFAULT_ALPARI_SPECS,
    GOLD_REF_SPREAD,
    NormalizedAllWeatherV5,
    analyze_scale_free_m1_context,
    compute_risk_parity_lot_scale,
)

GOLD_POINT = 0.01          # one gold "point" in price terms
GOLD_USD_PER_POINT = 1.0   # 0.01 lot on 100 oz => $1 per point


def _spec(symbol: str, *, fallback=None):
    """Known Alpari spec, else a gold-shaped fallback.

    An unknown symbol (a ticker added to the broker last week, a crypto pair) must not
    kill a run that is three files deep. The fallback is 2 digits / 0.01 lot / 100
    contract, and the caller warns loudly so nobody mistakes the row for a measured one.
    """
    spec = DEFAULT_ALPARI_SPECS.get(symbol)
    if spec is not None:
        return spec
    return fallback


def _rows(path: Path):
    with path.open("rb") as fh:
        for line in fh:
            if not line.endswith(b"\n"):
                break
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                yield row


def _thin(rows, frac: float):
    """Keep every Nth tick. Cuts runtime ~linearly while preserving price path shape.

    It changes the tape (fewer samples per second), so a fast run is for checking that
    a change MOVES something and for spotting the shape of the answer -- not for the
    final number. The script labels every row with the stride so this cannot be
    forgotten.
    """
    if frac >= 0.999:
        return rows
    step = max(1, int(round(1.0 / max(frac, 1e-6))))
    out = []
    for i, row in enumerate(rows):
        if i % step == 0:
            out.append(row)
    return out


def _quote_stats(path: Path, sample: int = 200_000) -> dict[str, int]:
    """Why a file might be unusable: no quotes, or one frozen price."""
    rows = quoted = flat = 0
    seen: set[tuple[float, float]] = set()
    for row in _rows(path):
        rows += 1
        bid = float(_get(row, "bid", default=0.0) or 0.0)
        ask = float(_get(row, "ask", default=0.0) or 0.0)
        if bid > 0.0 and ask > 0.0:
            if ask > bid:
                quoted += 1
            else:
                flat += 1
            if len(seen) < 5000:
                seen.add((bid, ask))
        if rows >= sample:
            break
    return {"rows": rows, "quoted": quoted, "flat": flat, "distinct": len(seen)}


_MID_CACHE: dict[str, float] = {}


def _median_mid(path: Path, sample: int = 4000) -> float:
    """Median mid price of the tape. Needed because FX profit currency is price-dependent."""
    key = str(path)
    if key in _MID_CACHE:
        return _MID_CACHE[key]
    mids: list[float] = []
    for row in _rows(path):
        bid = float(_get(row, "bid", default=0.0) or 0.0)
        ask = float(_get(row, "ask", default=0.0) or 0.0)
        if bid > 0.0 and ask > 0.0:
            mids.append(0.5 * (bid + ask))
            if len(mids) >= sample:
                break
    mids.sort()
    _MID_CACHE[key] = mids[len(mids) // 2] if mids else 0.0
    return _MID_CACHE[key]


_SPREAD_CACHE: dict[str, float] = {}


def _median_spread(path: Path, sample: int = 4000) -> float:
    """Median observed Bid/Ask spread, the same anchor the live runner calibrates against.

    Cached per file: the four stop-floor arms of one file are identical tapes, and
    re-reading a 200 MB log four times is what turned a 10 minute run into an hour.
    """
    key = str(path)
    if key in _SPREAD_CACHE:
        return _SPREAD_CACHE[key]
    spreads: list[float] = []
    for row in _rows(path):
        bid = float(_get(row, "bid", default=0.0) or 0.0)
        ask = float(_get(row, "ask", default=0.0) or 0.0)
        if bid > 0.0 and ask > bid:
            spreads.append(ask - bid)
            if len(spreads) >= sample:
                break
    spreads.sort()
    _SPREAD_CACHE[key] = spreads[len(spreads) // 2] if spreads else 0.0
    return _SPREAD_CACHE[key]


def _get(row: dict, *keys, default=0.0):
    for k in keys:
        v = row.get(k)
        if v is not None:
            return v
    return default


def _assert_stop_knob(eng) -> None:
    """Fail loudly if the checkout under PYTHONPATH predates the ATR floor.

    Without this the replay would silently return identical rows for 0.0 and 1.1 and
    look like "the change does nothing", which is the worst possible outcome here.
    """
    configs = []
    for name in ("fast_shock_engine", "shock_engine", "macro_engine", "calm_engine", "crypto_engine"):
        engine = getattr(eng.suite, name, None) if hasattr(eng, "suite") else None
        if engine is not None and hasattr(engine, "cfg"):
            configs.append(engine.cfg)
    # M5 lives on the wrapper, not the suite, and owns most of the real closes.
    if getattr(eng, "m5_engine", None) is not None and hasattr(eng.m5_engine, "cfg"):
        configs.append(eng.m5_engine.cfg)
    def _has_knob(c) -> bool:
        return hasattr(c, "min_sl_atr_mult") or hasattr(c, "min_stop_atr_mult")

    missing = [c for c in configs if not _has_knob(c)]
    if missing and not any(_has_knob(c) for c in configs):
        raise SystemExit(
            "this checkout has no ATR-floor knob on ANY engine config, so a stop floor "
            "cannot be replayed.\nPoint PYTHONPATH at a checkout that contains commit "
            "9d8c6a4 (the worktree recipe is in the audit docs) and run again.\n"
            f"configs without the knob: {sorted({type(c).__name__ for c in missing})}"
        )
    if missing:
        print(
            "  [warn] no ATR-floor knob on: "
            + ", ".join(sorted({type(c).__name__ for c in missing}))
            + " -- those engines replay unchanged",
            file=sys.stderr,
        )


def replay(
    path: Path,
    *,
    symbol: str,
    stop_atr: float,
    wave_model: str = "v5_m5_supertrend",
    sample: float = 1.0,
) -> dict:
    if stop_atr > 0:
        os.environ["TRADE_MCP_SL_MIN_ATR"] = str(stop_atr)
    else:
        os.environ.pop("TRADE_MCP_SL_MIN_ATR", None)
    spec = _spec(symbol, fallback=DEFAULT_ALPARI_SPECS["XAUUSD_i"])
    if symbol not in DEFAULT_ALPARI_SPECS:
        print(
            f"  [warn] {symbol} is not in DEFAULT_ALPARI_SPECS: assuming 2 digits, 0.01 lot "
            "and a 100 contract. The row's $ figures are INDICATIVE, not measured.",
            file=sys.stderr,
        )
    digits = getattr(spec, "digits", 2) or 2

    # A symbol is normalized so that its *spread* equals gold's reference spread, NOT so
    # that one tick equals one point. Using `price_scale=point` (0.01 for gold) left every
    # dollar threshold in the configs comparing against prices stretched 100x, which is why
    # an honest replay of this tape produced 0-2 closes. Mirror the live runner instead:
    # median observed spread / GOLD_REF_SPREAD.
    spread_obs = _median_spread(path)
    price_scale = max(spread_obs / GOLD_REF_SPREAD, 1e-5) if spread_obs > 0 else 1.0
    # JPY-quoted pairs divide by the price, so passing 0.0 made one tick worth
    # $100,000 instead of ~$1,015 -- a single trade then printed -$760. Use the real
    # mid of the tape, exactly like the live runner does.
    usd_per_unit = spec.usd_per_price_unit(_median_mid(path))
    lot_scale, _q_lot, _sl_usd, _clamped = compute_risk_parity_lot_scale(
        price_scale=price_scale,
        usd_per_price_unit=usd_per_unit,
        volume_min=spec.volume_min,
        volume_step=spec.volume_step,
    )
    eng = NormalizedAllWeatherV5(
        symbol=symbol,
        price_scale=price_scale,
        usd_per_price_unit=usd_per_unit,
        lot_scale=lot_scale,
        digits=digits,
        volume_min=spec.volume_min,
        volume_step=spec.volume_step,
        initial_capital_usd=1000.0,
        wave_model=wave_model,
    )
    print(
        f"  [cal] spread_median={spread_obs:.3f} price_scale={price_scale:.4f} lot_scale={lot_scale}",
        file=sys.stderr,
    )
    if price_scale > 50.0 or price_scale < 0.02:
        print(
            f"  [warn] price_scale={price_scale:.2f} is far from gold's 1.0. That is normal for "
            "BTCUSDT-style quotes (huge spread) but suspicious for anything else; the config's "
            "dollar thresholds are normalized by this number, so the row is only as good as it.",
            file=sys.stderr,
        )
    _assert_stop_knob(eng)
    if spread_obs <= 0.0:
        stats = _quote_stats(path)
        raise SystemExit(
            f"{path.name}: no usable Bid/Ask spread.\n"
            f"  rows with bid>0 and ask>bid: {stats['quoted']} of {stats['rows']}\n"
            f"  rows where bid and ask are IDENTICAL (a frozen feed, not a market): {stats['flat']}\n"
            f"  distinct prices in the file: {stats['distinct']}\n"
            "A file like this is a disconnected feed writing a constant quote. Replaying it "
            "would invent a strategy result out of a price that never moved."
        )
    if stop_atr > 0:
        print(f"  [info] TRADE_MCP_SL_MIN_ATR={stop_atr} -> min_stop_atr_mult on every engine", file=sys.stderr)
    ticks = closed = 0
    atr_ticks = 0          # ticks that carried a real ATR into the stop logic
    reasons: Counter = Counter()
    nets: list[float] = []
    engines_seen: Counter = Counter()
    mults_seen: set[float] = set()
    for _name in ("fast_shock_engine", "shock_engine", "macro_engine", "calm_engine"):
        _e = getattr(eng.suite, _name, None)
        if _e is not None and hasattr(_e, "cfg"):
            _m = getattr(_e.cfg, "min_stop_atr_mult", getattr(_e.cfg, "min_sl_atr_mult", None))
            if _m is not None:
                mults_seen.add(float(_m))
    if eng.m5_engine is not None:
        mults_seen.add(float(getattr(eng.m5_engine.cfg, "sl_atr_mult", 0.0)))
    prev = None
    # Causal M1 aggregation from the tape itself. Without this the floor has no ATR to
    # compare against and would silently do nothing, which is exactly the bug the
    # worker used to have.
    m1_bars: list[list[float]] = []
    cur_bucket: int | None = None
    cur_bar: list[float] | None = None
    m1_ctx: dict = {"bias": 0, "impulse": 0}
    seeds = 0              # segments re-warmed from real bars seen earlier
    synthetic_warmups = 0  # segments that had no history at all
    seg_start = False
    for row in _thin(_rows(path), sample):
        ts = float(_get(row, "ts", "time", "receipt", default=0.0) or 0.0)
        bid = float(_get(row, "bid", default=0.0) or 0.0)
        ask = float(_get(row, "ask", default=0.0) or 0.0)
        if ts <= 0 or bid <= 0 or ask <= 0:
            continue
        # A hole in the tape is a new segment, exactly like the live worker treats it.
        # Every segment must then be re-seeded from the M1 bars we have ALREADY seen
        # before it. reset_segment() throws the engine's candles and indicators away, so
        # without a re-seed the engine needs a fresh 120-minute warm-up before it can
        # signal once. That single omission is why this script reported 0 closes on real
        # files whose live journals hold hundreds of trades.
        if prev is not None and ts - prev > 120:
            eng.reset_segment()
            seg_start = True
        if prev is None:
            seg_start = True
        if seg_start:
            seg_start = False
            # Only bars strictly older than the new segment: no lookahead.
            hist = [b for b in m1_bars if b[0] + 60.0 <= ts]
            if len(hist) >= 60:
                eng.seed_m1_bars(hist[-120:], server_now_ts=hist[-1][0] + 60.0,
                                 spread=max(spread_obs, 0.0))
                seeds += 1
            elif prev is None:
                # Very first segment with no history yet: synthesise a flat warm-up so the
                # engines can at least start, and say so, because this row is then weak.
                bars = []
                for k in range(120, 0, -1):
                    bars.append([ts - 60 * k, bid - 0.2, bid + 0.2, bid - 0.2, bid, 1.0])
                eng.seed_m1_bars(bars, server_now_ts=ts - 60, spread=max(spread_obs, 0.0))
                synthetic_warmups += 1
        prev = ts

        # Roll the M1 bar forward from the same ticks, then re-derive the context once
        # per closed minute -- strictly causal, no lookahead.
        bucket = int(ts // 60) * 60
        mid_px = 0.5 * (bid + ask)
        if cur_bar is None:
            cur_bucket = bucket
            cur_bar = [float(bucket), mid_px, mid_px, mid_px, mid_px, 1.0]
        elif bucket > int(cur_bucket or 0):
            m1_bars.append(cur_bar)
            if len(m1_bars) > 120:
                m1_bars = m1_bars[-120:]
            cur_bucket = bucket
            cur_bar = [float(bucket), mid_px, mid_px, mid_px, mid_px, 1.0]
            if len(m1_bars) >= 4:
                m1_ctx = analyze_scale_free_m1_context(m1_bars, server_now_ts=ts)
        else:
            cur_bar[2] = max(cur_bar[2], mid_px)
            cur_bar[3] = min(cur_bar[3], mid_px)
            cur_bar[4] = mid_px
            cur_bar[5] += 1.0
        if float(m1_ctx.get("atr_price") or 0.0) > 0.0:
            atr_ticks += 1

        for ev in eng.on_tick(ts=ts, bid=bid, ask=ask, m1_context=m1_ctx):
            ticks += 1
            if ev.get("type") == "CLOSE_ALL":
                w = ev.get("wave") or {}
                engines_seen[str(ev.get("engine_label") or ev.get("engine") or "?")] += 1
                closed += 1
                reasons[str(w.get("exit_reason") or "?")] += 1
                nets.append(float(w.get("net_pnl_usd") or 0.0))
    # the wrapper reports closes through `waves_closed`, one row per engine close
    for w in eng.waves_closed:
        reason = str(w.get("exit_reason") or "?")
        if reason not in reasons:
            closed += 1
            reasons[reason] += 1
            nets.append(float(w.get("net_pnl_usd") or 0.0))
    wins = [n for n in nets if n > 0]
    gl = -sum(n for n in nets if n < 0)
    return {
        "stop_atr": stop_atr,
        "sample": sample,
        "events": ticks,
        "ticks_with_atr": atr_ticks,
        "segments": seeds + synthetic_warmups,
        "seeds_from_history": seeds,
        "synthetic_warmups": synthetic_warmups,
        # If this is huge the tape is being eaten by the flash-jump guard and the row
        # says nothing about the stop.
        "teleport_blocks": int(getattr(eng, "teleport_blocks", 0)),
        "closed": closed,
        "net": round(sum(nets), 2),
        "wr": round(100.0 * len(wins) / closed, 1) if closed else 0.0,
        "pf": round(sum(wins) / gl, 2) if gl > 0 else None,
        "by_reason": dict(reasons.most_common()),
        # Which engine actually traded, and with what stop multiplier. If M5 or VSNAP
        # never appear, their stop code was never exercised and their row means nothing.
        "engines": dict(engines_seen.most_common()),
        "stop_mult_seen": sorted({round(float(m), 2) for m in mults_seen}),
        "m5_stop_atr_mult": float(getattr(eng.m5_engine.cfg, "sl_atr_mult", 0.0)) if eng.m5_engine else None,
        "m5_floor_mult": float(getattr(eng.m5_engine.cfg, "min_stop_atr_mult", 0.0)) if eng.m5_engine else None,
    }


def main(argv: list[str] | None = None) -> int:
    for name in _scrub_env():
        print(
            f"  [env] ignoring {name} from your shell: both arms must replay the same clean baseline",
            file=sys.stderr,
        )
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--logs-dir", type=Path, required=True)
    ap.add_argument("--symbol", default="XAUUSD_i")
    ap.add_argument("--symbols", nargs="*", default=None, help="replay every s1_ticks_<sym>_*.jsonl found")
    ap.add_argument("--stop-atr", nargs="*", type=float, default=[0.0, 1.1, 1.5])
    ap.add_argument("--limit-files", type=int, default=0)
    ap.add_argument("--wave-model", default="v5_m5_supertrend",
                    help="v5_m5_supertrend (default) | v5_m5_pullback | v5_pure")
    ap.add_argument("--json-out", type=Path, default=None)
    ap.add_argument(
        "--sample",
        type=float,
        default=1.0,
        help="keep every Nth tick (0.3 = ~3x faster). For finding the shape of the "
        "answer, NOT for the final number; every row is labelled with the stride.",
    )
    args = ap.parse_args(argv)

    files_by_symbol: dict[str, list[Path]] = {}
    for path in sorted(args.logs_dir.glob("s1_ticks_*.jsonl")):
        parts = path.stem.split("_")
        sym = "_".join(parts[2:-1]) if len(parts) > 3 else args.symbol
        if args.symbols and sym not in set(args.symbols):
            continue
        files_by_symbol.setdefault(sym, []).append(path)
    if not files_by_symbol:
        print(f"no s1_ticks_*.jsonl in {args.logs_dir}", file=sys.stderr)
        return 2

    out = []
    for sym, files in sorted(files_by_symbol.items()):
        if args.limit_files:
            files = files[-args.limit_files :]
        for _fi, f in enumerate(files, 1):
            print(f"\n== {sym}  {f.name}   [{_fi}/{len(files)}]")
            print(f"  {'stop floor':>12s} {'closed':>7s} {'net$':>10s} {'WR':>7s} {'PF':>6s}  top reasons")
            for stop_atr in args.stop_atr:
                try:
                    r = replay(f, symbol=sym, stop_atr=stop_atr, wave_model=args.wave_model,
                               sample=args.sample)
                except SystemExit as exc:
                    # One dead file out of forty must not cost the owner the other thirty-nine.
                    print(f"  [skip] {exc}", file=sys.stderr)
                    break
                pf = "-" if r["pf"] is None else f"{r['pf']:.2f}"
                reasons = ", ".join(f"{k}={v}" for k, v in list(r["by_reason"].items())[:3])
                label = "OFF (today)" if stop_atr <= 0 else f"{stop_atr:.1f} ATR"
                if r["sample"] < 0.999:
                    label += f"/{r['sample']:g}x"
                print(
                    f"  {label:>12s} {r['closed']:>7d} {r['net']:>+10.2f} {r['wr']:>6.1f}% {pf:>6s}  {reasons}"
                )
                if r["closed"]:
                    eng_txt = ", ".join(f"{k}({v})" for k, v in r["engines"].items())
                    print(f"               engines that traded: {eng_txt}")
                    print(f"               stop multipliers in play: {r['stop_mult_seen']}")
                    if r.get("m5_stop_atr_mult") is not None:
                        print(
                            f"               M5 own stop: {r['m5_stop_atr_mult']:.1f}xATR"
                            f"  |  M5 floor: {r['m5_floor_mult']:.1f}xATR"
                        )
                if r["closed"] == 0:
                    print(
                        f"  [note] 0 closes on {r['segments']} segment(s): the tape was cut into "
                        f"{r['segments']} pieces by >120s holes ({r['synthetic_warmups']} with no "
                        "history to warm up from). 0 here means 'this file never set up', not "
                        "'the stop floor was inert'.",
                        file=sys.stderr,
                    )
                if stop_atr > 0 and r["ticks_with_atr"] == 0:
                    print(
                        "  [warn] the floor never had an ATR to compare against on this file "
                        "(0 ticks with M1 context) -- the row is not evidence either way",
                        file=sys.stderr,
                    )
                out.append({"file": f.name, "symbol": sym, **r})
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(out, indent=2), encoding="utf-8")
        print(f"\nreport -> {args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
