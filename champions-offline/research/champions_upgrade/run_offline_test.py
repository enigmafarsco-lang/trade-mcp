#!/usr/bin/env python3
"""Offline champions test on YOUR data. Read-only, no orders, no network. ORDERS=0.

Runs the pristine champion (baseline) and the validated upgrade (pyramid_1r)
on a year of M1 gold bars, then prints a compact block you can copy back.

Usage (from this folder, no PYTHONPATH needed):
    python run_offline_test.py --data alpari_gold_m1.csv.gz
    python run_offline_test.py --data my_recorded_m1.csv
    python run_offline_test.py --ticks my_recorded_ticks.csv
    python run_offline_test.py --data alpari_gold_m1.csv.gz --check
    python run_offline_test.py --data alpari_gold_m1.csv.gz --variants baseline pyramid_1r pyramid_05r

Inputs accepted:
  * .csv.gz / .csv  M1 bars. Time column: time_utc | time | datetime | timestamp
    (or date+time). OHLC: open/high/low/close. Spread: spread_points (1pt=$0.001,
    our MT5 export) | spread_usd | spread (treated as USD). Optional tick_volume.
  * --ticks  .csv/.jsonl with time + bid + ask  -> aggregated to M1 bid bars.
  A <data>.spec.json sidecar (written by export_mt5_data.py) is auto-detected so
  the test uses YOUR broker's contract size / tick value / point.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
import statistics as st
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "snapshot" / "src"))
sys.path.insert(0, str(HERE))

from replay import replay, SPEC as DEFAULT_SPEC, input_fingerprint  # noqa: E402
from trade_mcp.champions_paper_engine import ChampionsPaperEngine  # noqa: E402
from lab_engine import LabChampions  # noqa: E402
from run_experiments import VARIANTS  # noqa: E402

KIT_VERSION = "offline-kit-1.0"
DEFAULT_VARIANTS = ["baseline", "pyramid_1r"]


# --------------------------------------------------------------------------- loaders
def _parse_ts(v) -> float:
    """Accept epoch s/ms or a datetime string; return UTC epoch seconds."""
    s = str(v).strip()
    try:
        x = float(s)
        if x > 1e12:      # milliseconds
            x /= 1000.0
        if x > 1e9:       # plausible epoch seconds
            return x
    except ValueError:
        pass
    s2 = s.replace("T", " ").replace("Z", "").split("+")[0].strip()
    candidates = [s2]
    # strip fractional seconds ("...03:00:00.123") WITHOUT breaking dotted
    # MetaTrader dates ("2025.01.02 03:00"): only when the tail after the
    # last dot is pure digits (a fraction), never a date component.
    if "." in s2:
        tail = s2[s2.rfind(".") + 1:]
        if tail.isdigit():
            candidates.append(s2[: s2.rfind(".")])
    for cand in candidates:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S",
                    "%Y/%m/%d %H:%M", "%Y.%m.%d %H:%M:%S", "%Y.%m.%d %H:%M",
                    "%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M"):
            try:
                return datetime.strptime(cand, fmt).replace(tzinfo=timezone.utc).timestamp()
            except ValueError:
                continue
    raise ValueError(f"cannot parse timestamp: {v!r}")


def _open_text(path: Path):
    if str(path).endswith(".gz"):
        return gzip.open(path, "rt")
    return open(path, "r", encoding="utf-8-sig")


def _sniff_delim(sample: str) -> str:
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t").delimiter
    except csv.Error:
        return ","


def load_m1_any(path: Path, default_spread_usd: float):
    """Flexible M1 loader -> (bars[ts,o,h,l,c,vol], spreads_usd, meta).

    Accepts: Exness header (time_utc,...,spread_points at $0.001/pt), plain
    headers (date+time columns), MetaTrader angle headers
    (<DATE>,<TIME>,...,<SPREAD> in points) and headerless MetaTrader exports
    (date,time,open,high,low,close,tickvol,vol,spread in points).
    MetaTrader points on 2-digit gold are $0.01 each.
    """
    with _open_text(path) as f:
        sample = f.read(4096)
    delim = _sniff_delim(sample)
    with _open_text(path) as f:
        raw_rows = [r for r in csv.reader(f, delimiter=delim) if r]

    def _norm(c):
        return str(c).strip().strip("<>").strip().strip('"').lower()

    if not raw_rows:
        return [], [], {"spread_column": "(empty file)"}
    hdr = [_norm(c) for c in raw_rows[0]]
    if "open" in hdr and "close" in hdr:
        names, data = hdr, raw_rows[1:]
    else:
        base = ["date", "time", "open", "high", "low", "close", "tick_volume", "vol", "spread"]
        names = base[: len(raw_rows[0])]
        data = raw_rows
    rows = [{names[i]: (r[i] if i < len(r) else "") for i in range(len(names))} for r in data]
    cols = {c: c for c in names}

    def pick(*opts):
        for nm in opts:
            if nm in cols:
                return cols[nm]
        return None

    tcol = pick("time_utc", "time", "datetime", "timestamp", "date_time")
    dcol, tcol2 = pick("date"), pick("time")
    ocol, hcol, lcol, ccol = pick("open"), pick("high"), pick("low"), pick("close")
    vcol = pick("tick_volume", "volume", "vol")
    spcol = pick("spread_points", "spread_usd", "spread")
    if not (ocol and hcol and lcol and ccol):
        raise ValueError(f"CSV missing OHLC columns. Found: {names}")
    if not tcol and not (dcol and tcol2):
        raise ValueError(f"CSV missing time column. Found: {names}")
    used_spread_col = spcol
    bars, spreads = [], []
    for row in rows:
        try:
            if dcol and tcol2 and (tcol is None or tcol == "time"):
                ts = _parse_ts(str(row[dcol]).strip() + " " + str(row[tcol2]).strip())
            elif tcol:
                ts = _parse_ts(row[tcol])
            else:
                continue
            o, h, l, c = (float(row[k]) for k in (ocol, hcol, lcol, ccol))
            vol = float(row[vcol]) if vcol and row.get(vcol) else 0.0
            if spcol:
                raw = float(row[spcol] or 0.0)
                if spcol == "spread_points":
                    sp = raw * 0.001   # Exness points: 1pt = $0.001
                elif spcol == "spread":
                    sp = raw * 0.01    # MetaTrader points, 2-digit gold: 1pt = $0.01
                else:
                    sp = raw           # spread_usd already in dollars
            else:
                sp = default_spread_usd
            sp = max(0.05, min(sp, 2.0))
            bars.append([ts, o, h, l, c, vol])
            spreads.append(sp)
        except (ValueError, KeyError, TypeError):
            continue
    order = sorted(range(len(bars)), key=lambda i: bars[i][0])
    bars = [bars[i] for i in order]
    spreads = [spreads[i] for i in order]
    meta = {"spread_column": used_spread_col or f"(default {default_spread_usd} USD)"}
    return bars, spreads, meta


def load_ticks_any(path: Path):
    """Tick CSV/JSONL with time+bid+ask -> M1 bid bars + per-minute median spread."""
    ticks = []
    with _open_text(path) as f:
        head = f.read(2048)
    is_jsonl = head.lstrip().startswith("{")
    with _open_text(path) as f:
        if is_jsonl:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue
                t = d.get("time", d.get("ts", d.get("timestamp", d.get("time_utc"))))
                bid = d.get("bid"); ask = d.get("ask")
                if t is None or bid is None or ask is None:
                    continue
                try:
                    ticks.append((_parse_ts(t), float(bid), float(ask)))
                except (ValueError, TypeError):
                    continue
        else:
            delim = _sniff_delim(head)
            rdr = csv.DictReader(f, delimiter=delim)
            cols = {c.lower().strip(): c for c in (rdr.fieldnames or [])}
            tcol = next((cols[k] for k in ("time", "ts", "timestamp", "time_utc", "datetime") if k in cols), None)
            bcol, acol = cols.get("bid"), cols.get("ask")
            if not (tcol and bcol and acol):
                raise ValueError(f"tick file needs time+bid+ask columns. Found: {list(cols)}")
            for row in rdr:
                try:
                    ticks.append((_parse_ts(row[tcol]), float(row[bcol]), float(row[acol])))
                except (ValueError, KeyError, TypeError):
                    continue
    if not ticks:
        raise ValueError("no usable ticks (need time + bid + ask)")
    ticks.sort(key=lambda x: x[0])
    buckets = {}
    for ts, bid, ask in ticks:
        k = int(ts // 60 * 60)
        buckets.setdefault(k, []).append((bid, ask))
    bars, spreads = [], []
    for k in sorted(buckets):
        seq = buckets[k]
        bids = [b for b, _ in seq]
        sps = sorted(a - b for b, a in seq)
        sp = max(0.05, min(sps[len(sps) // 2], 2.0))
        bars.append([float(k), bids[0], max(bids), min(bids), bids[-1], float(len(seq))])
        spreads.append(sp)
    return bars, spreads, {"source": f"ticks aggregated ({len(ticks)} ticks)"}


def load_spec(data_path: Path, explicit: str | None):
    spec = dict(DEFAULT_SPEC)
    sidecar = None
    if explicit:
        sidecar = Path(explicit)
    else:
        base = str(data_path)
        for suf in (".csv.gz", ".csv", ".jsonl", ".gz"):
            if base.endswith(suf):
                base = base[: -len(suf)]
                break
        cand = Path(base + ".spec.json")
        if cand.exists():
            sidecar = cand
    if sidecar and sidecar.exists():
        try:
            user = json.loads(sidecar.read_text())
            spec.update({k: v for k, v in user.items() if v is not None})
            spec["_sidecar"] = str(sidecar)
        except (json.JSONDecodeError, OSError):
            pass
    return spec


# --------------------------------------------------------------------------- helpers
def utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def data_report(bars, spreads):
    if not bars:
        return "EMPTY DATA"
    sp = sorted(spreads)
    gaps = [bars[i + 1][0] - bars[i][0] for i in range(len(bars) - 1)]
    big = sum(1 for g in gaps if g > 3600)
    prices = [b[4] for b in bars]
    return (f"bars={len(bars)} range={utc(bars[0][0])}..{utc(bars[-1][0])} "
            f"spread_usd(med/min/max)={sp[len(sp)//2]:.3f}/{sp[0]:.3f}/{sp[-1]:.3f} "
            f"price(min/max)={min(prices):.2f}/{max(prices):.2f} gaps>1h={big}")


def make_factory(name, spec, args):
    kw = dict(spec=spec, enable_accel_engines=False, risk_pct=args.risk,
              min_h1_atr=5.0, initial_capital_usd=args.capital)
    knobs = VARIANTS[name]
    if knobs:
        return lambda: LabChampions(**kw, **knobs)
    return lambda: ChampionsPaperEngine(**kw)


def pristine_check(bars, spreads, spec, args):
    """LabChampions defaults must equal the pristine engine on the first ~40 days."""
    if not bars:
        return False, "empty data"
    end = bars[0][0] + 40 * 86400
    sub_b = [b for b in bars if b[0] < end]
    sub_s = spreads[:len(sub_b)]
    kw = dict(spec=spec, enable_accel_engines=False, risk_pct=args.risk,
              min_h1_atr=5.0, initial_capital_usd=args.capital)
    a = replay(sub_b, sub_s, engine_factory=lambda: ChampionsPaperEngine(**kw),
               commission_per_lot=args.commission)
    b = replay(sub_b, sub_s, engine_factory=lambda: LabChampions(**kw),
               commission_per_lot=args.commission)
    fields = ("trade_id", "engine", "side", "entry", "exit", "volume",
              "net_pnl_usd", "exit_reason", "initial_stop_dist_price")
    same = len(a.trades) == len(b.trades)
    if same:
        for x, y in zip(a.trades, b.trades):
            if any(x.get(f) != y.get(f) for f in fields):
                same = False
                break
    return same, f"{len(a.trades)} vs {len(b.trades)} trades on first {len(sub_b)} bars"


# --------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="Offline champions test (read-only, ORDERS=0).")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--data", help="M1 bars .csv.gz / .csv")
    src.add_argument("--ticks", help="recorded ticks .csv / .jsonl (time,bid,ask)")
    ap.add_argument("--spec", default=None, help="broker spec .json (auto-detected if omitted)")
    ap.add_argument("--variants", nargs="*", default=DEFAULT_VARIANTS,
                    help=f"variants to run (default {DEFAULT_VARIANTS}); choose from {sorted(VARIANTS)}")
    ap.add_argument("--start", default=None, help="YYYY-MM-DD (optional)")
    ap.add_argument("--end", default=None, help="YYYY-MM-DD (optional)")
    ap.add_argument("--commission", type=float, default=7.0, help="USD per lot round-turn (default 7)")
    ap.add_argument("--capital", type=float, default=1000.0)
    ap.add_argument("--risk", type=float, default=1.5, help="risk percent (default 1.5)")
    ap.add_argument("--spread-usd", type=float, default=0.30,
                    help="fallback spread if the file has no spread column (default 0.30)")
    ap.add_argument("--out", default="offline_result.json")
    ap.add_argument("--check", action="store_true", help="only run the pristine-equivalence self-test")
    args = ap.parse_args()

    for v in args.variants:
        if v not in VARIANTS:
            ap.error(f"unknown variant {v!r}; choose from {sorted(VARIANTS)}")

    path = Path(args.ticks or args.data)
    if not path.exists():
        ap.error(f"file not found: {path}")
    if args.ticks:
        bars, spreads, meta = load_ticks_any(path)
    else:
        bars, spreads, meta = load_m1_any(path, args.spread_usd)
    if not bars:
        ap.error("no usable bars loaded from the file")
    spec = load_spec(path, args.spec)

    print(f"=== CHAMPIONS OFFLINE TEST {KIT_VERSION} ===", flush=True)
    print(f"data file : {path}", flush=True)
    print(f"loader    : {meta}", flush=True)
    print(f"data      : {data_report(bars, spreads)}", flush=True)
    print(f"spec      : symbol={spec.get('symbol')} point={spec.get('point')} "
          f"contract={spec.get('trade_contract_size')} tick_value={spec.get('trade_tick_value')} "
          f"sidecar={spec.get('_sidecar', 'none (default XAUUSD_i)')}", flush=True)
    print(f"params    : capital={args.capital} risk={args.risk}% commission={args.commission}$/lot "
          f"min_h1_atr=5.0 accel=off", flush=True)

    if args.check:
        ok, detail = pristine_check(bars, spreads, spec, args)
        print(f"\nPRISTINE SELF-TEST: {'PASS' if ok else 'FAIL'} ({detail})", flush=True)
        print("=== END ===", flush=True)
        return

    start = int(datetime.strptime(args.start, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()) if args.start else None
    end = int(datetime.strptime(args.end, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()) if args.end else None

    print(f"\nRunning {len(args.variants)} variant(s) on {len(bars)} bars "
          f"(each may take several minutes; please wait)...", flush=True)
    results = []
    for i, name in enumerate(args.variants, 1):
        t0 = time.time()
        print(f"[{i}/{len(args.variants)}] {name} ...", flush=True)
        res = replay(bars, spreads, engine_factory=make_factory(name, spec, args),
                     start_ts=start, end_ts=end, commission_per_lot=args.commission)
        el = round(time.time() - t0, 1)
        s = res.summary
        print(f"    done in {el}s: n={s.get('trades',0)} net={s.get('net_after_cost_usd')} "
              f"pf={s.get('pf')} dd={s.get('max_dd_usd_after')}", flush=True)
        results.append({"variant": name, "knobs": VARIANTS[name], "elapsed_s": el,
                        "summary": s, "silence": res.silence, "trades": res.trades,
                        "fingerprint": res.fingerprint})

    Path(args.out).write_text(json.dumps(results, indent=1))

    # ---- compact copy-paste block ----
    fp = results[0]["fingerprint"] if results else "?"
    print("\n=== CHAMPIONS OFFLINE RESULT v1 (copy ALL lines between the markers) ===", flush=True)
    win = ""
    if start or end:
        win = f" window={args.start or 'start'}..{args.end or 'end'}"
    print(f"kit={KIT_VERSION} data={path.name} bars={len(bars)} "
          f"range={utc(bars[0][0])}..{utc(bars[-1][0])}{win}", flush=True)
    sp = sorted(spreads)
    print(f"spread_usd med={sp[len(sp)//2]:.3f} min={sp[0]:.3f} max={sp[-1]:.3f} "
          f"spec={spec.get('symbol')} contract={spec.get('trade_contract_size')} "
          f"tick_value={spec.get('trade_tick_value')}", flush=True)
    print(f"params capital={args.capital} risk={args.risk}% commission={args.commission} "
          f"fingerprint={fp}", flush=True)
    for r in results:
        s = r["summary"]
        print(f"{r['variant']:18s} n={s.get('trades',0):3d} net={s.get('net_after_cost_usd',0):9.2f} "
              f"pf={s.get('pf')} wr={s.get('win_rate_pct')} dd={s.get('max_dd_usd_after')} "
              f"expR={s.get('expectancy_r')} top5={s.get('top5_share_of_gross_profit')}", flush=True)
    by = {r["variant"]: r for r in results}
    if "baseline" in by and "pyramid_1r" in by:
        b, p = by["baseline"]["summary"], by["pyramid_1r"]["summary"]
        dn = round(p.get("net_after_cost_usd", 0) - b.get("net_after_cost_usd", 0), 2)
        print(f"delta(pyramid_1r - baseline) net={dn}", flush=True)
        multi = [t for t in by["pyramid_1r"]["trades"] if t.get("legs_count", 1) > 1]
        if multi:
            print(f"pyramided={len(multi)} maxvol={max(t['volume'] for t in by['pyramid_1r']['trades'])} "
                  f"pyramid_net={round(sum(t['net_after_cost_usd'] for t in multi),2)}", flush=True)
    print("=== END CHAMPIONS OFFLINE RESULT ===", flush=True)
    print(f"\nFull detail saved to: {args.out}  (you can also attach this file)", flush=True)
    print("Copy the block between the === markers back to the chat.", flush=True)


if __name__ == "__main__":
    main()
