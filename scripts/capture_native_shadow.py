#!/usr/bin/env python3
"""Fresh independent, loopback-read-only shadow. No worker, broker executor or journal replay."""

from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import signal
import sys
import time
import uuid
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

import daytrade_multi_symbol_live as paper  # noqa: E402
from daytrade_m1_paper_window import ReadOnlyNativeFeed  # noqa: E402
from daytrade_mt5_readonly_check import Blocked, loopback_native  # noqa: E402
from record_multi_ticks_live import _fetch_all_symbols_rows, _fetch_batch_quotes, _server_now  # noqa: E402

from trade_mcp.all_weather_paper import AllWeatherPaperSuite  # noqa: E402
from trade_mcp.bridge.native import find, terminal_connection  # noqa: E402
from trade_mcp.config import Config, load_dotenv  # noqa: E402
from trade_mcp.native_observation import MODELS, SCHEMA, T2_END, permitted  # noqa: E402
from trade_mcp.native_shadow import NativeTrace  # noqa: E402
from trade_mcp.s1_velocity_surfer import analyze_m1_sr_context  # noqa: E402

GOLD = "XAUUSD_i"
ALL = [GOLD, *sum(paper.PRESET_DEFINITIONS["all"], [])]


class Journal:
    def __init__(self, stream):
        self.stream = stream
        self.rows = 0

    def write(self, kind, **data):
        self.rows += 1
        line = json.dumps(
            {"kind": kind, "n": self.rows, **data}, allow_nan=False, separators=(",", ":")
        )
        self.stream.write((line + "\n").encode())


def economic_spec(row):
    # No invented contract, currency or minimum for economic comparisons. The
    # strategy still uses its native worker's calibration (recorded separately).
    def pos(*keys):
        try:
            x = float(find(row, *keys))
        except (TypeError, ValueError):
            return None
        return x if 0 < x < math.inf else None

    return {
        "ccy": str(find(row, "currency_profit", "profit_currency") or "").upper(),
        "contract": pos("trade_contract_size", "contract_size"),
        "min": pos("volume_min"),
        "step": pos("volume_step"),
        "tick_size": pos("trade_tick_size", "tick_size"),
        "tick_value": pos("trade_tick_value", "tick_value"),
    }


def fx_units(spec, quotes, *, fresh, evidence):
    """Executable credit/debit USD per price unit per lot, same received quote batch only."""
    c, size = spec["ccy"], spec["contract"]
    if not size:
        return None
    if c == "USD":
        # For a linear USD-profit contract don't pass contradictory tick economics.
        tick, value = spec["tick_size"], spec["tick_value"]
        if tick and value and abs(value / tick - size) > 0.02 * size:
            return None
        return [size, size]
    # Use only a direct USD pair, then the observed EURJPY/USDJPY chain if necessary.
    for sym, inverse in ((f"{c}USD_i", False), (f"USD{c}_i", True)):
        if sym in quotes and sym in fresh:
            q = quotes[sym]
            evidence[sym] = q
            return (
                [size / q["ask"], size / q["bid"]]
                if inverse
                else [size * q["bid"], size * q["ask"]]
            )
    if c == "EUR" and {"USDJPY_i", "EURJPY_i"} <= fresh:
        j, e = quotes["USDJPY_i"], quotes["EURJPY_i"]
        evidence.update(USDJPY_i=j, EURJPY_i=e)
        return [size * e["bid"] / j["ask"], size * e["ask"] / j["bid"]]
    return None


def run(args, feed, log, stop, session):
    symbols = args.symbols
    srv_ts, label = _server_now(feed)
    anchor = time.monotonic()
    rows = _fetch_all_symbols_rows(feed, include_hidden=True)
    specs = paper._override_specs_from_live_rows(
        paper.load_alpari_specs(ROOT / "reports/paper_live/alpari_wave_symbols_scan.json"), rows
    )
    econ = {str(find(r, "symbol", "name", "symbol_name")): economic_spec(r) for r in rows}
    refs = paper._load_reference_spreads()
    counts = defaultdict(Counter)
    traces, seeds, contexts, asof, requested, seed_spreads = {}, {}, {}, {}, {}, {}
    previous, changed, last_m1_close = {}, {}, {}
    # Missing quotes are counted, never subscribed. submit() is called ONLY for quoted
    # symbols with missing_quote=False: no Market Watch changes, including in the history reader.
    history = paper._BackgroundM1Refresh(args.feed_factory, symbols)
    started = time.monotonic()
    first = time.time()
    last_any_quote = started
    last_status = started - 60
    stop_reason = "duration"
    try:
        while time.monotonic() - started < args.minutes * 60:
            if stop():
                stop_reason = "interrupt"
                break
            if not permitted(time.time()):
                stop_reason = "holdout_boundary"
                break
            now = time.monotonic()
            if now - anchor >= 20:
                try:
                    srv_ts, label = _server_now(feed)
                except (Blocked, OSError, RuntimeError, ValueError):
                    stop_reason = "clock_read_failed"
                    break
                anchor = time.monotonic()
            quotes = _fetch_batch_quotes(feed, args.quote_symbols, individual_fallback=False)
            receipt, mono = time.time(), time.monotonic()
            if not permitted(receipt):
                stop_reason = "holdout_boundary"
                break
            ts = srv_ts + mono - anchor
            valid = {s: q for s, q in quotes.items() if 0 < q["bid"] <= q["ask"] <= 1e12}
            if any(s in valid for s in symbols):
                last_any_quote = mono
            for sym, q in valid.items():
                if q != previous.get(sym):
                    changed[sym] = receipt
                    previous[sym] = dict(q)
            fresh = {s for s in valid if 0 <= receipt - changed[s] <= 30}
            updates = history.collect()
            for sym, upd in updates.items():
                if upd is None:
                    counts[sym]["history_failures"] += 1
                    continue
                _, bars, stamp = upd
                # Discard forming bars, including samples in the worker's 1s tolerance.
                bars = [row for row in bars if row[0] + 60 <= stamp]
                analyze = (
                    analyze_m1_sr_context if sym == GOLD else paper.analyze_scale_free_m1_context
                )
                contexts[sym] = analyze(bars, server_now_ts=stamp)
                asof[sym] = stamp
                last_m1_close[sym] = max((b[0] + 60 for b in bars), default=None)
                if not seeds.get(sym):
                    seeds[sym] = traces[sym].router.seed_m1_bars(
                        bars, server_now_ts=stamp, spread=seed_spreads[sym]
                    )
                    log.write(
                        "seed",
                        symbol=sym,
                        utc=receipt,
                        chart_asof=stamp,
                        bars=len(bars),
                        accepted=seeds[sym],
                    )
            for sym in symbols:
                c = counts[sym]
                c["polls"] += 1
                if sym not in valid:
                    c["no_quote"] += 1
                    continue
                q = valid[sym]
                bid, ask = q["bid"], q["ask"]
                if sym not in specs or sym not in econ:
                    c["no_spec_row"] += 1
                    continue
                if sym not in traces:
                    ref = paper._select_live_ref_spread(sym, refs, ask - bid)
                    if sym == GOLD:
                        router = AllWeatherPaperSuite(
                            engine_version="v5",
                            wave_model=args.model,
                            risk_multiplier=args.risk_mult,
                        )
                    else:
                        router, _ = paper.build_symbol_engine(
                            sym,
                            spec=specs[sym],
                            ref_spread=ref,
                            mid_price=(bid + ask) / 2,
                            capital_usd=1000,
                            risk_mult=args.risk_mult,
                            session_hours_only=args.session_hours_only,
                            wave_model=args.model,
                        )
                    t = traces[sym] = NativeTrace(router, sym)
                    seed_spreads[sym] = ask - bid if sym == GOLD else ref
                    log.write(
                        "config",
                        symbol=sym,
                        utc=receipt,
                        ref_spread=ref,
                        spec=asdict(specs[sym]),
                        econ=econ[sym],
                        **t.config(),
                    )
                t = traces[sym]
                refresh = 15 if sym == GOLD else 5 if t.router._has_open_position() else 60
                if mono - requested.get(sym, -math.inf) >= refresh:
                    history.submit(
                        sym,
                        label + timedelta(seconds=ts - srv_ts),
                        ts,
                        feed.chart_clock,
                        missing_quote=False,
                    )
                    requested[sym] = mono
                if sym not in contexts:
                    c["waiting_history"] += 1
                    continue
                _, frame = t.step(ts, receipt, bid, ask, contexts[sym])
                if frame:
                    fx = {}
                    frame.update(
                        units=fx_units(econ[sym], valid, fresh=fresh, evidence=fx),
                        fx=fx,
                        m1_asof=asof[sym],
                        last_m1_close=last_m1_close[sym],
                        m1_seeded=seeds.get(sym, 0),
                        quote_age=receipt - changed[sym],
                    )
                    log.write(**frame)
                    c["frames"] += 1
            if mono - last_status >= 60:
                ticks = sum(t.counts["ticks"] for t in traces.values())
                print(
                    f"CAPTURE {session[:8]} symbols={len(traces)}/{len(symbols)} ticks={ticks} orders=0",
                    flush=True,
                )
                log.stream.flush()
                last_status = mono
            if mono - started >= 120 and not any(t.counts["ticks"] for t in traces.values()):
                stop_reason = "no_dispatch"
                break
            if mono - last_any_quote >= 120:
                stop_reason = "feed_lost"
                break
            time.sleep(max(0.0, args.poll_seconds - (time.monotonic() - now)))
    finally:
        history.close()
    # Never synthesize end-of-file exits. Open parents remain explicitly right-censored.
    log.write(
        "end",
        session=session,
        start_utc=first,
        utc=time.time(),
        reason=stop_reason,
        coverage={
            s: dict(counts[s] + (traces[s].counts if s in traces else Counter())) for s in symbols
        },
        open_at_end={s: [p["id"] for p in t.parents()] for s, t in traces.items() if t.seq},
        pending_at_end={s: len(t.queued) for s, t in traces.items()},
    )
    print(f"STOP reason={stop_reason} open parents censored (no forced exits)", flush=True)
    return (
        0
        if stop_reason not in ("clock_read_failed", "feed_lost")
        and any(t.counts["ticks"] for t in traces.values())
        else 2
    )


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dir", required=True, type=Path)
    p.add_argument(
        "--env-file",
        type=Path,
        help="read the existing local terminal configuration; never written/copied",
    )
    p.add_argument("--symbols", nargs="+", choices=ALL, default=ALL)
    p.add_argument("--model", choices=MODELS, default=MODELS[0])
    p.add_argument("--risk-mult", type=float, default=1.0)
    p.add_argument(
        "--session-hours-only",
        action="store_true",
        help="PAPER only; Gold uses its native per-engine sessions",
    )
    p.add_argument("--minutes", type=float, default=180)
    p.add_argument("--poll-seconds", type=float, default=0.5)
    args = p.parse_args(argv)
    if not (
        0 < args.minutes <= 24 * 60
        and 0.25 <= args.poll_seconds <= 10
        and 0.25 <= args.risk_mult <= 5
    ):
        p.error("invalid duration, poll interval or risk multiplier")
    start = time.time()
    if not permitted(start) or T2_END <= start < T2_END + 4 * 3600:
        p.error("reserved Dec 7–11 UTC; also leave four hours for the M1 history window")
    args.symbols = list(dict.fromkeys(args.symbols))
    args.quote_symbols = list(
        dict.fromkeys([*args.symbols, "USDJPY_i", "EURJPY_i", "EURUSD_i", "GBPUSD_i"])
    )
    if args.env_file:
        load_dotenv(args.env_file)
    os.environ.update(TRADE_MCP_ALLOW_TRADING="false", TRADE_MCP_PAPER_TRADING="true")
    cfg = Config.from_env()
    args.feed_factory = lambda: ReadOnlyNativeFeed(
        cfg.mcp_url, cfg.mcp_token, args.symbols[0], timeout=8
    )
    halted = False

    def stop(*_):
        nonlocal halted
        halted = True

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, stop)
    session = uuid.uuid4().hex
    path = (
        args.dir
        / f"native-shadow-{datetime.fromtimestamp(start, timezone.utc):%Y%m%dT%H%M%SZ}-{session}.jsonl.gz"
    )
    part = path.with_suffix(".gz.partial")
    try:
        with loopback_native():
            feed = args.feed_factory()
            feed.client.connect()
            if terminal_connection(feed._call("terminal_get_info", {})) is not True:
                raise Blocked("terminal_disconnected")
            args.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            with (
                os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as fh,
                gzip.GzipFile(fileobj=fh, mode="wb", compresslevel=1) as gz,
            ):
                log = Journal(gz)
                log.write(
                    "run",
                    schema=SCHEMA,
                    session=session,
                    revision=os.environ.get("RESEARCH_REV", "unpinned"),
                    utc=start,
                    symbols=args.symbols,
                    poll_seconds=args.poll_seconds,
                    model=args.model,
                    risk_mult=args.risk_mult,
                    session_hours_only=args.session_hours_only,
                    source="independent_native_readonly",
                    orders=0,
                )
                print(f"BEGIN native shadow | {path} | orders=0", flush=True)
                rc = run(args, feed, log, lambda: halted, session)
        # Publish only after the gzip CRC and the completeness footer are on disk.
        os.link(part, path)  # exclusive publication; never overwrite another run
        part.unlink()
        print(f"END trace={path} status={rc} orders=0", flush=True)
        return rc
    except Exception as exc:
        # Network exceptions can include terminal details; never print credentials or copy .env.
        print(
            f"Capture incomplete ({type(exc).__name__}); check local loopback feed/config, visible symbols and writable scratch. No worker was started.",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
