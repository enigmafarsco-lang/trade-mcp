#!/usr/bin/env python3
"""Prospective T2 vs independently thinned range entries. Offline, receipt-only, no orders."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import stat
import sys
import tempfile
from collections import Counter
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from itertools import pairwise
from pathlib import Path
from statistics import mean

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))  # isolated python -I -S; no pip or live installation
import inspect_owner_logs as inv  # noqa: E402
import offline_m5_turn_ladder as sim  # noqa: E402
import offline_owner_regimes as owner  # noqa: E402

lab = sim.lab
PROTOCOL = "owner-t2-forward/v1"
BASE, TARGET = "ALL_WAVES", "T2_LONGER"
RULES = {r.name: r for r in owner.RULES if r.name in (BASE, TARGET)}
TRAIN = "2026-12-02"
SOURCE = (
    HERE.parent / "reports/research/owner-handoffs/2026-12-02-c1df09b49223e399/model-summary.jsonl"
)
SOURCE_SHA = "242185f83f5f105f3532110ee7c356058346cee14b8d02dc955db65a02eac41d"
DAYS = tuple(date(2026, 12, 7) + timedelta(days=i) for i in range(5))
END = datetime.combine(DAYS[-1] + timedelta(days=1), time.min, timezone.utc)
SEEDS = tuple(range(16))
MIN_WARM_SECONDS = 1800  # additional observed WARM time, not the candle warmup


def replay_sources_digest() -> str:
    """Identify the actual offline feed, policies and spec definitions even in a git archive."""
    digest = hashlib.sha256()
    for path in (
        Path(__file__),
        Path(sim.__file__),
        Path(lab.__file__),
        Path(owner.__file__),
        Path(inv.__file__),
        Path(sys.modules[lab.AlpariSymbolSpec.__module__].__file__),
    ):
        data = path.read_bytes()
        digest.update(path.name.encode("ascii") + b"\0" + len(data).to_bytes(8, "big") + data)
    return digest.hexdigest()


def plan() -> dict:
    """Fix offer acceptance before reading any holdout tape; never fit a P/L or fill target."""
    raw = SOURCE.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SOURCE_SHA:
        raise ValueError("calibration summary differs from the pinned public handoff")
    rates = {}
    for line in raw.splitlines():
        r = json.loads(line)
        if (
            r["type"] == "arm"
            and r["day_file"] == TRAIN
            and r["clock"] == "VERIFIED"
            and r["policy"] in RULES
        ):
            rates.setdefault(r["symbol"], {})[r["policy"]] = r["gates"]["signals"]
    if len(rates) != 21 or any(
        s not in lab.DEFAULT_ALPARI_SPECS or not 0 < c[TARGET] <= c[BASE] for s, c in rates.items()
    ):
        raise ValueError("incomplete calibration offers")
    return dict(
        protocol=PROTOCOL,
        calibration_day=TRAIN,
        clock="VERIFIED",
        calibration_before_utc_exclusive="2026-12-02T17:14:08Z",
        calibration_sha256=SOURCE_SHA,
        replay_sources_sha256=replay_sources_digest(),
        probability="T2_LONGER / ALL_WAVES pre-occupancy range signals in calibration, per symbol",
        offers_by_symbol=rates,
        days_utc=[d.isoformat() for d in DAYS],
        end_utc_exclusive=END.isoformat(),
        seeds=list(SEEDS),
        min_warm_seconds=MIN_WARM_SECONDS,
        frequency_check="descriptive only: both active and ratio of larger to smaller entry count (T2 vs blind mean) <= 1.25; exclude no seeds",
        money_resolution="individual arm levels rounded to cents; T2 minus mean sign unresolved within one cent",
        primary="T2 stress_marked USD minus all-seed mean, per common observed warm hour, per symbol/day",
        costs="same native bid/ask, default specs, fee 0, one extra entry spread per leg for stress",
        gate="BLAKE2b-64(protocol|ISO file day|symbol|decimal seed|verified quote index), big-endian",
        coverage="report every planned cell; no replacement days, symbols, or seeds",
    )


def blind_gate(day: date, symbol: str, seed: int, num: int, den: int):
    if not 0 <= num <= den or den <= 0:
        raise ValueError("invalid pre-period offer probability")
    prefix = f"{PROTOCOL}|{day.isoformat()}|{symbol}|{seed}|".encode("ascii")
    threshold = ((1 << 64) * num) // den

    def accept(index: int) -> bool:
        bits = hashlib.blake2b(prefix + str(index).encode("ascii"), digest_size=8).digest()
        return int.from_bytes(bits, "big") < threshold

    return accept


def replay_cell(rows, day, spec, fx, offers, *, costs=sim.DEFAULT_COSTS, seeds=SEEDS):
    """Only the gate differs. No model reads another basket, the final entry count or wave labels."""
    engines = {name: owner.Engine(rule, spec, costs) for name, rule in RULES.items()}
    for seed in seeds:
        name = f"BLIND_{seed:02d}"
        rule = replace(RULES[BASE], name=name)
        engines[name] = owner.Engine(
            rule,
            spec,
            costs,
            offer_gate=blind_gate(day, spec.symbol, seed, offers[TARGET], offers[BASE]),
        )
    feed = owner.EngineFeed(engines)
    prev = None
    segments = priced = 0
    for i, q, new in sim.observed_quotes(rows):
        if q.receipt is None:
            raise ValueError("holdout needs a verified receipt")
        if new:
            if prev is not None:
                feed.end(*prev)
            segments += 1
            feed.begin()
            features = sim.TapeSignal(spec.digits)
        sig = features.update(q)
        unit = lab.usd_unit(spec, q, fx)
        # These two range rules do not consult native entry events or an M5 warm window.
        feed.step(i, q, sig, features.bars.m5, unit, False, 0)
        priced += int(feed.history.frame is not None and unit is not None)
        prev = (i, q)
    if prev is not None:
        feed.end(*prev)
    seconds = sum(v["seconds"] for v in feed.exposure.values())
    coverage = dict(
        segments=segments,
        warm_quotes=feed.warm_ticks,
        priced_warm_quotes=priced,
        warm_seconds=round(seconds, 3),
        waves={k: dict(v) for k, v in feed.waves.counts.items()},
    )
    if not feed.warm_ticks or not priced:
        return dict(
            **coverage,
            status="no_30_complete_m1" if not feed.warm_ticks else "no_warm_usd_conversion",
        )

    def hourly(value):
        return round(3600 * value / seconds, 6) if seconds else None

    target_keys = engines[TARGET].stats[TARGET].paired.keys()
    arms = {}
    for name, e in engines.items():
        st = e.stats[name]
        a = st.summary()
        arm = arms[name] = {
            k: a[k]
            for k in (
                "entries",
                "closed",
                "censored",
                "net",
                "gross_loss",
                "end_mark",
                "marked",
                "stress_marked",
                "segment_dd",
            )
        }
        arm.update(
            signals=e.gates["signals"],
            blind_skipped=e.gates["blind_skip"],
            passed_screen=e.gates["signals"] - e.gates["blind_skip"],
            common_closed_with_t2=len(st.paired.keys() & target_keys),
            entries_per_warm_hour=hourly(a["entries"]),
            stress_per_warm_hour=hourly(a["stress_marked"]),
        )
    t, b = arms[TARGET], arms[BASE]
    twins = [arms[f"BLIND_{s:02d}"] for s in seeds]
    # Differences are computed from the SAME public cent-rounded levels shown for every seed.
    cents = [round(a["stress_marked"] * 100) for a in twins]
    tc = round(t["stress_marked"] * 100)
    avg = mean(cents) / 100
    diff = (tc * len(cents) - sum(cents)) / (100 * len(cents))
    counts = [a["entries"] for a in twins]
    # A diagnostic, NOT a filter on seeds or a post-hoc matching/reweighting rule.
    total = sum(counts)
    target_total = t["entries"] * len(counts)
    if not min(target_total, total):
        frequency = "inactive_one_or_both"
    elif 4 * max(target_total, total) <= 5 * min(target_total, total):
        frequency = "within_1.25x"
    else:
        frequency = "t2_less_frequent" if target_total < total else "t2_more_frequent"
    compared = dict(
        frequency_flag=frequency,
        stress_sign="within_rounding"
        if abs(tc * len(cents) - sum(cents)) <= len(cents)
        else ("better" if diff > 0 else "worse"),
        all_entries=b["entries"],
        all_stress=b["stress_marked"],
        t2_entries=t["entries"],
        t2_closed=t["closed"],
        t2_censored=t["censored"],
        t2_stress=t["stress_marked"],
        blind_entries_min=min(counts),
        blind_entries_mean=mean(counts),
        blind_entries_max=max(counts),
        delta_entries_per_warm_hour=hourly(t["entries"] - mean(counts)),
        blind_zero_entry_seeds=counts.count(0),
        blind_stress_min=min(cents) / 100,
        blind_stress_mean=round(avg, 6),
        blind_stress_max=max(cents) / 100,
        t2_stress_per_warm_hour=t["stress_per_warm_hour"],
        blind_stress_mean_per_warm_hour=hourly(avg),
        delta_stress=round(diff, 6),
        delta_stress_per_warm_hour=hourly(diff),
        t2_above_seeds=sum(tc > x for x in cents),
        t2_equal_seeds=cents.count(tc),
        t2_below_seeds=sum(tc < x for x in cents),
    )
    if not seconds:
        flag = "no_warm_duration"  # a last-quote entry can still have a boundary mark
    elif seconds < MIN_WARM_SECONDS:
        flag = "short_warm_coverage"
    elif priced < feed.warm_ticks:
        flag = "partial_warm_fx"
    elif not b["signals"]:
        flag = "no_range_offers"
    else:
        flag = "primary_coverage"  # includes abstention; never select by P/L or fill count
    return dict(**coverage, status="modeled", coverage_flag=flag, arms=arms, comparison=compared)


def pin_files(root: Path, symbols):
    if not root.is_dir():
        raise ValueError("one authoritative log directory is required")
    pins = {}
    for day in DAYS:
        for sym in symbols:
            path = root / f"s1_ticks_{sym.replace(' ', '_')}_{day:%Y%m%d}.jsonl"
            try:
                st = path.lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"{path.name}: not a regular day tape")
            pins[day, sym] = path, st
    return pins


def load_day_tape(pin, day, symbol, manifest):
    if pin is None:
        return None, "missing_file"
    path, st = pin
    start = datetime.combine(day, time.min, timezone.utc).timestamp()
    with inv.safe_open(path, st) as src:
        tape = lab.Tape(
            path, st.st_size, start, start + 86400, set(), source=src, expected_symbol=symbol
        )
        end = path.lstat()
        if any(
            not os.path.samestat(st, x)
            or (st.st_size, st.st_mtime_ns) != (x.st_size, x.st_mtime_ns)
            for x in (os.fstat(src.fileno()), end)
        ):
            raise ValueError(f"{path.name}: completed file changed; use one stable source")
    manifest.append(
        dict(day_file=day.isoformat(), symbol=symbol, bytes=st.st_size, sha256=tape.meta["sha256"])
    )
    if tape.meta["wrong_symbol"]:
        return tape, "conflicting_symbol"
    if any(a.receipt > b.receipt for a, b in pairwise(tape.rows)):
        return tape, "ambiguous_receipt_order"
    if not tape.rows:
        return tape, "no_verified_rows" if st.st_size else "empty_file"
    return tape, None


def study(root: Path, *, now: datetime) -> tuple[dict, list]:
    if now < END:
        raise ValueError("holdout is not closed: run after 2026-12-12 00:00 UTC (use --plan now)")
    protocol = plan()
    rates = protocol["offers_by_symbol"]
    pins = pin_files(root, sorted(rates))  # all days and FX inputs pinned BEFORE the first read
    manifest, strata = [], []
    for day in DAYS:
        fx, cached = {}, {}
        for s in ("USDJPY_i", "EURJPY_i"):
            tape, status = cached[s] = load_day_tape(pins.get((day, s)), day, s, manifest)
            if status is None:
                fx[s] = lab.Rates(tape)
        for s in sorted(rates):
            tape, status = (
                cached[s] if s in cached else load_day_tape(pins.get((day, s)), day, s, manifest)
            )
            r = dict(day_file=day.isoformat(), symbol=s, clock="VERIFIED")
            if tape is not None:
                r.update(
                    verified_quotes=len(tape.rows),
                    unverified_rows=tape.meta["unverified_clock"],
                    outside_window=tape.meta["outside_window"],
                    bad_quotes=tape.meta["bad_quote"],
                    malformed_rows=tape.meta["malformed"],
                    partial_tail=tape.meta["partial_tail"],
                    wrong_symbol=tape.meta["wrong_symbol"],
                )
            spec = lab.DEFAULT_ALPARI_SPECS[s]
            if not status and not spec.usd_per_unit_override and s != "USDJPY_i":
                need = {"JPY": {"USDJPY_i"}, "EUR": {"EURJPY_i", "USDJPY_i"}}.get(
                    spec.currency_profit, set()
                )
                if need - fx.keys():
                    status = "missing_verified_fx"
            if status:
                r["status"] = status
            else:
                r.update(replay_cell(tape.rows, day, spec, fx, rates[s]))
            strata.append(r)
    return dict(
        plan=protocol,
        orders_submitted=0,
        scope="offline prospective model, not worker or broker P/L",
        status_counts=dict(Counter(r["status"] for r in strata)),
        strata=strata,
    ), manifest


TABLE = (
    "day_file",
    "symbol",
    "clock",
    "status",
    "coverage_flag",
    "verified_quotes",
    "warm_seconds",
    "priced_warm_quotes",
    "frequency_flag",
    "stress_sign",
    "all_entries",
    "all_stress",
    "t2_entries",
    "t2_closed",
    "t2_censored",
    "t2_stress",
    "blind_entries_min",
    "blind_entries_mean",
    "blind_entries_max",
    "blind_zero_entry_seeds",
    "delta_entries_per_warm_hour",
    "blind_stress_min",
    "blind_stress_mean",
    "blind_stress_max",
    "t2_stress_per_warm_hour",
    "blind_stress_mean_per_warm_hour",
    "delta_stress",
    "delta_stress_per_warm_hour",
    "t2_above_seeds",
    "t2_equal_seeds",
    "t2_below_seeds",
)


def save(report, manifest, parent: Path) -> Path:
    out = Path(tempfile.mkdtemp(dir=parent, prefix="t2-holdout."))
    for name, data in [("report.json", report), ("private-inputs.json", manifest)]:
        with (out / name).open("x", encoding="utf-8") as f:
            os.fchmod(f.fileno(), 0o600)
            json.dump(data, f, sort_keys=True, allow_nan=False, indent=2)
            f.write("\n")
    with (out / "summary.tsv").open("x", encoding="utf-8", newline="") as f:
        os.fchmod(f.fileno(), 0o600)
        writer = csv.DictWriter(f, TABLE, delimiter="\t", lineterminator="\n")
        writer.writeheader()
        for r in report["strata"]:
            fields = r | r.get("comparison", {})
            writer.writerow({k: fields.get(k) for k in TABLE})
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--plan", action="store_true", help="Show the locked protocol; no tapes needed"
    )
    group.add_argument(
        "--logs-dir",
        type=Path,
        help="One stable recorder root. Outputs go to a NEW private temporary directory",
    )
    args = p.parse_args(argv)
    try:
        if args.plan:
            print(json.dumps(plan(), sort_keys=True, indent=2, allow_nan=False))
            return 0
        root = args.logs_dir.expanduser().resolve()
        report, manifest = study(root, now=datetime.now(timezone.utc))
        # Do not let tempfile probe-write a candidate directory inside the input tree.
        parent = Path(os.environ.get("TMPDIR") or "/tmp").resolve(strict=True)
        if parent.is_relative_to(root):
            raise ValueError("temporary output parent must be outside the input tree")
        out = save(report, manifest, parent)
    except (TypeError, ValueError, OSError, KeyError, OverflowError) as exc:
        p.exit(2, f"Offline T2 holdout: {exc}\n")
    print(
        f"SUMMARY={out}/summary.tsv\nALL_SEEDS={out}/report.json\nLOCAL_ONLY={out}/private-inputs.json"
    )
    return 0 if any(r.get("coverage_flag") == "primary_coverage" for r in report["strata"]) else 2


if __name__ == "__main__":
    raise SystemExit(main())
