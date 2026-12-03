#!/usr/bin/env python3
"""Replay the native red-parent experiment on stored s1_ticks files; never capture or trade.

Test today's pinned router on historical sampled quotes, NOT the state/intent of an old worker.
The primary 120-minute seed and shorter 30-minute sensitivity are never pooled or substituted.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import sys
import tempfile
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from itertools import product
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import capture_native_shadow as native  # noqa: E402
import native_replay_tapes as tapes  # noqa: E402
import read_native_shadow as reader  # noqa: E402

from trade_mcp.multi_symbol_aw_v4 import DEFAULT_ALPARI_SPECS  # noqa: E402

PROTOCOL = "recorded-native-red/1"
DAYS = tuple(
    date.fromisoformat(d) for d in ("2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03")
)
SEEDS = (120, 30)
DOMAINS = (tapes.VERIFIED, tapes.LEGACY)


@dataclass(frozen=True)
class Policy:
    model: str = native.MODELS[0]
    risk_mult: float = 1.0
    session_hours_only: bool = False
    stress: float = 0.5


def venue(s):
    return "GOLD_SHADOW" if s == native.GOLD else "PAPER"


def economics(spec):
    return dict(
        ccy=spec.currency_profit,
        contract=spec.contract_size,
        min=spec.volume_min,
        step=spec.volume_step,
        tick_size=None,
        tick_value=None,
    )


class SeededPath:
    """One uninterrupted symbol, clock and seed policy; natural native lifecycle only."""

    def __init__(self, symbol, day, first, q, bars, policy, fee):
        spec = DEFAULT_ALPARI_SPECS[symbol]
        self.econ = economics(spec)
        spread = first.ask - first.bid
        ref = native.paper._select_live_ref_spread(
            symbol, native.paper.ACTIVE_MEDIAN_SPREAD_DEFAULTS, spread
        )
        if symbol == native.GOLD:
            router = native.AllWeatherPaperSuite(
                engine_version="v5", wave_model=policy.model, risk_multiplier=policy.risk_mult
            )
        else:
            router, _ = native.paper.build_symbol_engine(
                symbol,
                spec=spec,
                ref_spread=ref,
                mid_price=(first.bid + first.ask) / 2,
                capital_usd=1000,
                risk_mult=policy.risk_mult,
                session_hours_only=policy.session_hours_only,
                wave_model=policy.model,
            )
        self.t = native.NativeTrace(router, symbol)
        self.accepted = router.seed_m1_bars(
            bars, server_now_ts=q.ts, spread=spread if symbol == native.GOLD else ref
        )
        config = self.t.config()
        self.calibration = {
            k: config[k] for k in ("price_scale", "lot_scale", "native_usd_per_unit")
        }
        self.calibration.update(segment=q.segment, first_dispatch_chart=q.ts, seed_m1=self.accepted)
        self.study = reader.SymbolStudy(
            dict(config, econ=self.econ, spec={"digits": spec.digits}),
            f"{day}/{symbol}/{q.domain}/{q.segment}/seed{len(bars)}",
            fee,
            policy.stress,
            chart_only_day=day.isoformat() if q.utc is None else None,
        )

    def step(self, q, ctx, asof, last_close, rates):
        _, f = self.t.step(q.ts, q.utc, q.bid, q.ask, ctx)
        if f:
            f.update(
                units=tapes.units(self.t.symbol, self.econ, q, rates),
                m1_seeded=self.accepted,
                last_m1_close=last_close,
                m1_asof=asof,
                quote_age=q.age,
            )
            self.t.counts["frames_missing_economics"] += f["units"] is None
            self.study.frame(f)

    def finish(self, counts, pairs):
        s = self.study
        counts.update(self.t.counts)
        counts.update(s.c)
        counts.update(
            seeded_segments=1,
            right_censored=len(s.parents),
            pending_censored=len(self.t.queued),
            selected_censored=sum(w.choice is not None for w in s.parents.values()),
        )
        pairs.extend(s.pairs)


def replay_file(day, symbol, quotes, rates, policy, fee):
    coverage = {d: Counter() for d in DOMAINS}
    counts = {(d, n): Counter() for d in DOMAINS for n in SEEDS}
    pairs, configs = defaultdict(list), defaultdict(list)
    engines = {}
    first = prev = None
    analyze = (
        native.analyze_m1_sr_context
        if symbol == native.GOLD
        else native.paper.analyze_scale_free_m1_context
    )

    def finish():
        for n, path in engines.items():
            key = (first.domain, n)
            path.finish(counts[key], pairs[key])
        engines.clear()

    for q in quotes:
        c = coverage[q.domain]
        if prev is None or q.segment != prev.segment:
            finish()
            first = q
            bars = tapes.BidMinutes(q.ts)
            ctx = asof = None
            c["segments"] += 1
        else:
            c["observed_seconds"] += q.ts - prev.ts if q.utc is None else q.utc - prev.utc
        prev = q
        c["quotes"] += 1
        c.setdefault("first_chart", q.ts)
        c["last_chart"] = q.ts
        if q.utc is not None:
            c.setdefault("first_receipt_utc", q.utc)
            c["last_receipt_utc"] = q.utc
        c["recorded_bias_present"] += q.recorded_bias is not None
        roll = bars.update(q.ts, q.bid)
        if roll:
            c["complete_observed_m1"] += 1
            c["max_contiguous_m1"] = max(c["max_contiguous_m1"], bars.total)
            if bars.total >= min(SEEDS):
                history = list(bars.closed)
                ctx = analyze(history, server_now_ts=q.ts)
                asof = q.ts
                if bars.total in SEEDS:
                    path = engines[bars.total] = SeededPath(
                        symbol, day, first, q, history, policy, fee
                    )
                    configs[q.domain, bars.total].append(path.calibration)
        if ctx is not None and q.recorded_bias is not None:
            c["comparable_bias_ticks"] += 1
            c["reconstructed_bias_disagrees"] += ctx["bias"] != q.recorded_bias
        for path in engines.values():
            path.step(q, ctx, asof, bars.closed[-1][0] + 60, rates)
    finish()  # no synthetic CLOSE_ALL at an EOF, freeze, gap, date or schema boundary
    return coverage, counts, pairs, configs


def counting(group):
    c = Counter()
    for r in group:
        c.update(r["native"])
    return dict(
        symbol_days_requested=len(group),
        symbol_days_read=sum(bool(r["input"].get("quotes")) for r in group),
        symbol_days_dispatched=sum(bool(r["native"].get("ticks")) for r in group),
        quotes=sum(r["input"].get("quotes", 0) for r in group),
        ticks=c["ticks"],
        opens=c["native_opens"],
        occupancy=c["decision:occupancy"],
        red_opposite_offers=c["offer:red_opposite"],
        selected=c["selected_parents"],
        acted=c["acted_parents"],
        censored=c["right_censored"],
        selected_censored=c["selected_censored"],
        frames_missing_economics=c["frames_missing_economics"],
        pairs=c["pairs"],
    )


def totals(cells, pairs, days, symbols):
    # Emit even unobserved strata. Never pool overlapping seed arms, UTC and legacy or Gold and PAPER.
    grouped = []
    for rows in (cells, pairs):
        groups = defaultdict(list)
        for r in rows:
            key = (r["venue"], r["clock"], r["seed_minutes"])
            groups[(r["file_day"],) + key].append(r)
            groups[("ALL",) + key].append(r)
        grouped.append(groups)
    result = []
    for key in product(
        [*map(str, sorted(days)), "ALL"], sorted({venue(s) for s in symbols}), DOMAINS, SEEDS
    ):
        g, ps = (groups[key] for groups in grouped)
        day, v, d, n = key
        result.append(
            dict(
                file_day=day,
                venue=v,
                clock=d,
                seed_minutes=n,
                symbol="ALL",
                status="aggregate",
                **counting(g),
                comparison=reader.result(ps) if ps else None,
            )
        )
    return result


def study(root, days, symbols, policy, fee, overrides, *, inventory=None, progress=None):
    if not days or len(days) > 4 or len(set(days)) != len(days) or max(days) > tapes.LAST_DAY:
        raise ValueError("choose 1..4 distinct historical file-days no later than 2026-12-03")
    if not symbols or set(symbols) - set(native.ALL) or len(set(symbols)) != len(symbols):
        raise ValueError("unknown, missing or duplicate symbol")
    crosses = set()
    ccys = {DEFAULT_ALPARI_SPECS[s].currency_profit for s in symbols if s != "USDJPY_i"}
    if ccys & {"EUR", "JPY"}:
        crosses.add(tapes.FX[0])
    if "EUR" in ccys:
        crosses.add(tapes.FX[1])
    needed = set(symbols) | crosses
    # Stat ALL byte limits before replaying the first symbol; no filename discovery/tail follow.
    pins = {day: tapes.tape_io.pin_day(root, day, sorted(needed)) for day in days}
    limits = {}
    if inventory is not None:
        names = {f"s1_ticks_{s.replace(' ', '_')}_{d:%Y%m%d}.jsonl" for d in days for s in needed}
        limits = tapes.inventory_prefixes(inventory, names)
        pins = {
            d: {s: pin for s, pin in group.items() if pin[0].name in limits}
            for d, group in pins.items()
        }
    manifest, cells, all_pairs = [], [], []
    bounds = {}
    read_days, primary_days = set(), set()
    for day in sorted(days):
        sources = pins[day]
        rates, fx_hash = {}, {}
        for name in sorted(crosses):
            if name not in sources:
                manifest.append(
                    dict(
                        file_day=str(day),
                        symbol=name,
                        role="cross_rate",
                        usable=False,
                        present=False,
                    )
                )
                continue
            meta = Counter()
            idx = tapes.PriorRates(
                tapes.samples(sources[name], day, name, meta, limits.get(sources[name][0].name))
            )
            ok = not any(
                meta[k] for k in ("rewound_receipt", "bad_in_tagged_section", "untagged_after_tag")
            )
            if ok:
                rates[name] = idx
            fx_hash[name] = meta["sha256"]
            manifest.append(
                dict(
                    file_day=str(day),
                    symbol=name,
                    role="cross_rate",
                    usable=bool(ok and idx.times),
                    **meta,
                )
            )
        for symbol in symbols:
            if progress:
                progress(f"{day} {symbol}")
            meta = Counter()
            quotes = (
                tapes.samples(
                    sources[symbol],
                    day,
                    symbol,
                    meta,
                    limits.get(sources[symbol][0].name),
                    legacy_after=bounds.get(symbol),
                )
                if symbol in sources
                else ()
            )
            cover, counts, pairs, configs = replay_file(
                day, symbol, quotes, rates, policy, overrides.get(symbol, fee)
            )
            if symbol in fx_hash and meta["sha256"] != fx_hash[symbol]:
                raise ValueError("FX prefix changed between reads")
            manifest.append(
                dict(
                    file_day=str(day),
                    symbol=symbol,
                    role="instrument",
                    present=symbol in sources,
                    **meta,
                )
            )
            for d in DOMAINS:
                c = cover[d]
                if c["quotes"]:
                    read_days.add(day)
                    if d == tapes.LEGACY:
                        bounds[symbol] = c["last_chart"]
                for n in SEEDS:
                    k = (d, n)
                    tally = counts[k]
                    ps = pairs[k]
                    for r in ps:
                        r.update(file_day=str(day), clock=d, seed_minutes=n)
                    all_pairs.extend(ps)
                    if n == SEEDS[0] and tally["ticks"]:
                        primary_days.add(day)
                    status = (
                        "not_in_inventory"
                        if inventory is not None
                        and f"s1_ticks_{symbol.replace(' ', '_')}_{day:%Y%m%d}.jsonl" not in limits
                        else "missing_file"
                        if symbol not in sources
                        else "empty_file"
                        if not meta["bytes"]
                        else "no_rows_in_stratum"
                        if not c["quotes"]
                        else "too_short_for_seed"
                        if not tally["ticks"]
                        else "no_eligible_pairs"
                        if not ps
                        else "paired"
                    )
                    cells.append(
                        dict(
                            file_day=str(day),
                            symbol=symbol,
                            venue=venue(symbol),
                            clock=d,
                            seed_minutes=n,
                            fee=overrides.get(symbol, fee),
                            status=status,
                            input=dict(c),
                            native=dict(tally),
                            calibrations=configs[k],
                            comparison=reader.result(ps) if ps else None,
                        )
                    )
    return dict(
        protocol=PROTOCOL,
        revision=os.environ.get("RESEARCH_REV", "working-tree"),
        source="native_model_on_recorded_quotes_not_original_worker",
        prefix_policy="inventory_root_1_hash_verified"
        if inventory is not None
        else "byte_lengths_at_run_start",
        orders=0,
        days=list(map(str, sorted(days))),
        symbols=symbols,
        model=policy.model,
        risk_mult=policy.risk_mult,
        session_hours_only=policy.session_hours_only,
        fee_per_lot=fee,
        symbol_fees=overrides,
        stress_spreads_per_fill=policy.stress,
        primary_seed_minutes=SEEDS[0],
        sensitivity_seed_minutes=SEEDS[1],
        days_with_quotes=list(map(str, sorted(read_days))),
        days_with_primary_dispatch=list(map(str, sorted(primary_days))),
        economics="pinned DEFAULT_ALPARI_SPECS linear-contract assumptions; executable as-of FX",
        inputs=manifest,
        cells=cells,
        totals=totals(cells, all_pairs, days, symbols),
    ), all_pairs


def comparison_table(rows, stream):
    fields = (
        "file_day",
        "venue",
        "symbol",
        "status",
        "clock",
        "seed_minutes",
        "symbol_days_requested",
        "symbol_days_read",
        "symbol_days_dispatched",
        "quotes",
        "ticks",
        "opens",
        "occupancy",
        "red_opposite_offers",
        "selected",
        "acted",
        "censored",
        "selected_censored",
        "frames_missing_economics",
        "pairs",
    )
    amounts = (
        "hold_net",
        "reduce_net",
        "hedge_net",
        "reduce_delta_net",
        "hedge_delta_net",
        "hedge_minus_reduce",
        "hold_stress_net",
        "reduce_stress_net",
        "hedge_stress_net",
    )
    writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
    writer.writerow(fields + amounts)
    for r in rows:
        comp = r["comparison"] or {}
        writer.writerow([r[k] for k in fields] + [comp.get(k, "NA") for k in amounts])


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--logs-dir", required=True, type=Path)
    p.add_argument(
        "--inventory",
        type=Path,
        help="optional exact bytes of the root 1 tapes previously inspected (private inventory.json.gz)",
    )
    p.add_argument(
        "--days", nargs="+", type=date.fromisoformat, default=list(DAYS), metavar="YYYY-MM-DD"
    )
    p.add_argument("--symbols", nargs="+", choices=native.ALL, default=native.ALL)
    p.add_argument("--model", choices=native.MODELS, default=native.MODELS[0])
    p.add_argument("--risk-mult", type=float, default=1)
    p.add_argument("--session-hours-only", action="store_true")
    p.add_argument(
        "--fee-per-lot",
        type=float,
        required=True,
        help="round-trip USD/lot; 0 explicitly means spread only",
    )
    p.add_argument("--symbol-fee", action="append", default=[], metavar="SYMBOL=USD")
    p.add_argument("--stress-spreads", type=float, default=0.5)
    p.add_argument(
        "--pairs", action="store_true", help="also save private per-parent evidence locally"
    )
    args = p.parse_args(argv)
    overrides = {}
    for val in args.symbol_fee:
        s, _, value = val.partition("=")
        try:
            f = float(value)
        except ValueError:
            p.error("--symbol-fee requires SYMBOL=USD")
        if s not in args.symbols or s in overrides:
            p.error("unknown or duplicate --symbol-fee")
        overrides[s] = f
    if not 0.25 <= args.risk_mult <= 5 or not all(
        0 <= x < math.inf for x in (args.stress_spreads, args.fee_per_lot, *overrides.values())
    ):
        p.error("invalid costs or risk")
    if any(
        os.environ.get(k) for k in ("TRADE_MCP_GOLD_M5_ATR_LEN", "TRADE_MCP_GOLD_M5_COUNTER_STREAK")
    ):
        p.error("use pinned default Gold knobs, not inherited worker settings")
    tmp = Path(tempfile.gettempdir()).resolve()
    if any(
        tmp.is_relative_to(base)
        for base in (args.logs_dir.resolve(), Path(__file__).resolve().parents[1])
    ):
        p.error("choose private scratch outside logs and checkout")
    try:
        report, pairs = study(
            args.logs_dir,
            args.days,
            args.symbols,
            Policy(args.model, args.risk_mult, args.session_hours_only, args.stress_spreads),
            args.fee_per_lot,
            overrides,
            inventory=args.inventory,
            progress=lambda s: print("REPLAY", s, file=sys.stderr, flush=True),
        )
    except (OSError, ValueError, EOFError) as exc:
        print(f"INCOMPLETE: {exc}; no totals", file=sys.stderr)
        return 2
    # Private run directory even without the POSIX wrapper. Do not write into the input tree.
    out = Path(tempfile.mkdtemp(dir=tmp, prefix="native-red-replay."))
    with (out / "summary.json").open("x") as f:
        json.dump(report, f, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if args.pairs:
        with (out / "private-pairs.jsonl").open("x") as f:
            for r in pairs:
                print(json.dumps(r, allow_nan=False), file=f)
    with (out / "comparison.tsv").open("x", newline="") as f:
        # This is the only handoff file needed. No timestamps, price paths or input fingerprints.
        meta = {
            k: report[k]
            for k in (
                "protocol",
                "revision",
                "model",
                "risk_mult",
                "session_hours_only",
                "prefix_policy",
                "fee_per_lot",
                "symbol_fees",
                "stress_spreads_per_fill",
                "primary_seed_minutes",
            )
        }
        print("#", json.dumps(meta, sort_keys=True), file=f)
        comparison_table([*report["totals"], *(r | counting([r]) for r in report["cells"])], f)
    print("TABLE=" + str(out / "comparison.tsv"))
    print("SUMMARY=" + str(out / "summary.json"))
    print(
        "BEGIN",
        PROTOCOL,
        report["revision"],
        f"model={args.model} risk={args.risk_mult} "
        f"roundtrip_fee={args.fee_per_lot} symbol_fees={json.dumps(overrides, sort_keys=True)} stress={args.stress_spreads} "
        "primary_seed=120 sensitivity_seed=30 orders=0",
    )
    comparison_table(report["totals"], sys.stdout)
    usable = sum(r["seed_minutes"] == SEEDS[0] for r in pairs)
    print(
        f"END NATIVE_REPLAY requested_days={len(args.days)} days_with_quotes={len(report['days_with_quotes'])} "
        f"days_with_primary_dispatch={len(report['days_with_primary_dispatch'])} primary_pairs={usable} "
        f"sensitivity_pairs={len(pairs) - usable} orders=0"
    )
    return 0 if usable and len(report["days_with_primary_dispatch"]) == len(args.days) else 2


if __name__ == "__main__":
    raise SystemExit(main())
