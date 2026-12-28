#!/usr/bin/env python3
"""Tick-second test of one candidate symbol vs gold: goals 1 and 2.

Goal 1 (confirmation): gold moved over horizon H; does the candidate moving
in the expected direction (same sign for EURUSD/GBPUSD/AUDUSD, opposite for
DXY/USDxxx) make the gold move more likely to continue?
Goal 1b (early confirmation, 3m): gold has a strong 20-minute trend; did the
candidate move meaningfully in the expected direction over the last 3 minutes?
Goal 1c (pullback): inside a strong gold trend, gold pulls back over 3m; does
the candidate hold its trend or pull back too - which predicts continuation?
Goal 2 (seconds lead): candidate spikes over 2/5/10s; does gold react in the
next 2-60s (same expected direction), especially when gold was quiet during
the candidate spike (isolated events)? Lead-lag correlations both ways too.

Candidate tick CSV formats supported (one row per tick, last tick per second
wins, no invented seconds):
  - Dukascopy GMT exports (esmaeil999 release zips on GitHub):
        GmtTime,Bid,Ask,BidVolume,AskVolume   e.g. 2026-08-03 01:23:45.123
  - MT5-style exports:  DateTime,Bid,Ask,...   e.g. 20231115 00:00:00.050
Use --clock-offset-seconds to convert a broker-clock file to UTC
(e.g. 7200 for a UTC+2 file). Gold side: 1-second files from
scripts/prepare_xau_1s.py (UTC). Do not mix clocks.

Examples:
  # EURUSD tick month (UTC+2 file) vs gold 1s, Nov-Dec 2023:
  python3 scripts/cross_symbol_tick_candidates_check.py \
      --gold-dir /tmp/xau_novdec23/XAUUSD_duka --from 2023-11-15 --to 2023-12-15 \
      --candidate-csv "2023.12.17EURUSD_TICK_UTCPlus02.csv" \
      --clock-offset-seconds 7200 --expected-sign +1 --label EURUSD
  # GBPUSD Dukascopy GMT ticks (release zip unzipped), Aug 2026:
  python3 scripts/cross_symbol_tick_candidates_check.py \
      --gold-dir data/xau_1s_2026-06_12/XAUUSD_duka --from 2026-08-01 --to 2026-08-31 \
      --candidate-csv gbpusd_ticks.csv --expected-sign +1 --label GBPUSD
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path

HORIZONS = (10, 30, 60, 180, 300, 1200)
SPIKE_W = (2, 5, 10)
SPIKE_FH = (2, 5, 10, 30, 60)


def _parse_ts(text: str) -> int | None:
    text = text.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y%m%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return int(datetime.strptime(text, fmt).replace(tzinfo=timezone.utc).timestamp())
        except ValueError:
            continue
    return None


def load_candidate_1s(path: Path, date_from: str, date_to: str,
                      clock_offset_seconds: int = 0) -> dict[int, float]:
    """Aggregate candidate ticks to 1-second last-tick mid (UTC epoch seconds)."""
    t0 = int(datetime.fromisoformat(date_from).replace(tzinfo=timezone.utc).timestamp())
    t1 = int(datetime.fromisoformat(date_to).replace(tzinfo=timezone.utc).timestamp()) + 86400
    out: dict[int, float] = {}
    with path.open(newline="", encoding="utf-8", errors="ignore") as fh:
        reader = csv.DictReader(fh)
        fields = {f.lower(): f for f in (reader.fieldnames or [])}
        ts_key = next((fields[k] for k in ("gmttime", "datetime", "timestamp", "time") if k in fields), None)
        if ts_key is None:
            raise ValueError(f"no timestamp column in {path} (have {reader.fieldnames})")
        for row in reader:
            try:
                if str(row[ts_key]).strip().isdigit() and len(str(row[ts_key]).strip()) >= 12:
                    sec = int(float(row[ts_key])) // 1000  # epoch milliseconds
                else:
                    sec = _parse_ts(str(row[ts_key]))
                if sec is None:
                    continue
                sec -= clock_offset_seconds
                if not (t0 <= sec < t1):
                    continue
                bid, ask = float(row[fields["bid"]]), float(row[fields["ask"]])
            except (ValueError, KeyError, TypeError):
                continue
            if bid > 0 and ask > 0:
                out[sec] = (bid + ask) / 2.0  # last tick of the second wins
    return out


def load_gold_1s(gold_dir: Path, date_from: str, date_to: str) -> dict[int, float]:
    out: dict[int, float] = {}
    for path in sorted(gold_dir.glob("XAUUSD_duka_*.jsonl.gz")):
        day = path.stem.split("_")[-1].replace(".jsonl", "")
        if not (date_from <= day <= date_to):
            continue
        import gzip
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                    bid, ask, ts = float(row["bid"]), float(row["ask"]), int(row["ts"])
                except (ValueError, KeyError, TypeError):
                    continue
                if bid > 0 and ask > 0:
                    out[ts] = (bid + ask) / 2.0
    return out


def pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    return sxy / math.sqrt(sxx * syy) if sxx > 0 and syy > 0 else None


def logret(series: dict[int, float], ts: int, horizon: int) -> float | None:
    a, b = series.get(ts), series.get(ts - horizon)
    return math.log(a / b) if a and b else None


def _minute_closes(series: dict[int, float]) -> dict[int, float]:
    """Last price at each minute boundary (sec % 60 == 0 keys present)."""
    return {t: v for t, v in series.items() if t % 60 == 0}


def estimate_time_shift(gold: dict[int, float], cand: dict[int, float],
                        expected_sign: int = 1) -> list[tuple[int, float | None, int]]:
    """Scan candidate clock shifts (seconds) maximizing contemporaneous
    correlation of 60s returns. Shift s means true_time = file_time + s,
    i.e. apply clock_offset_seconds = -s in load_candidate_1s.
    Returns [(shift_seconds, corr, n), ...] sorted best-first (corr may be
    None when a shift has too few common minutes)."""
    g = _minute_closes(gold)
    c = _minute_closes(cand)
    gret = {t: logret(g, t, 60) for t in g}
    results = []
    for shift in range(-10800, 10801, 300):
        xs, ys = [], []
        for t, gr in gret.items():
            if gr is None:
                continue
            cr = logret(c, t - shift, 60)
            if cr is not None:
                xs.append(gr)
                ys.append(expected_sign * cr)
        results.append((shift, pearson(xs, ys), len(xs)))
    results.sort(key=lambda r: (r[1] is None, -(r[1] if r[1] is not None else -9)))
    return results


def _pct(values: list[float], q: float) -> float:
    s = sorted(values)
    return s[min(len(s) - 1, int(q * len(s)))]


def _block(rows: list[tuple[float, float, float]]) -> dict:
    if not rows:
        return {"n": 0, "cont_rate": None, "signed_mean_bp": None}
    cont = sum(1 for gp, _, fut in rows if (fut > 0) == (gp > 0)) / len(rows)
    sm = sum(math.copysign(abs(f), g) for g, _, f in rows) / len(rows) * 1e4
    return {"n": len(rows), "cont_rate": cont, "signed_mean_bp": sm}


def analyse(gold: dict[int, float], cand: dict[int, float], expected_sign: int) -> dict:
    common = sorted(set(gold) & set(cand))
    report: dict = {"common_seconds": len(common), "goal1_confirmation": {},
                    "leadlag_corr": {}, "spike_events": {}}

    for h in HORIZONS:  # goal 1, non-overlapping stride = H
        rows = []
        for t in common:
            if t % h:
                continue
            gp, cp = logret(gold, t, h), logret(cand, t, h)
            a, b = gold.get(t + h), gold.get(t)
            if gp is None or cp is None or not a or not b or gp == 0 or cp == 0:
                continue
            rows.append((gp, expected_sign * cp, math.log(a / b)))
        agree = [r for r in rows if (r[1] > 0) == (r[0] > 0)]
        disagree = [r for r in rows if (r[1] > 0) != (r[0] > 0)]
        report["goal1_confirmation"][str(h)] = {
            "base": _block(rows), "agree": _block(agree), "disagree": _block(disagree)}

    for w in SPIKE_W:  # goal 2 lead-lag correlations, every second
        for fh in (2, 5, 10, 30):
            xs, ys, xr, yr = [], [], [], []
            for t in common:
                cr, a, b = logret(cand, t, w), gold.get(t + fh), gold.get(t)
                if cr is not None and a and b:
                    xs.append(expected_sign * cr)
                    ys.append(math.log(a / b))
                gr, a2, b2 = logret(gold, t, w), cand.get(t + fh), cand.get(t)
                if gr is not None and a2 and b2:
                    xr.append(gr)
                    yr.append(expected_sign * math.log(a2 / b2))
            report["leadlag_corr"][f"w{w}_fh{fh}"] = {
                "cand_to_gold": pearson(xs, ys), "gold_to_cand": pearson(xr, yr), "n": len(xs)}

    for w in SPIKE_W:  # goal 2 spike events
        cabs = [abs(r) for t in common if (r := logret(cand, t, w)) is not None]
        gabs = [abs(r) for t in common if (r := logret(gold, t, w)) is not None]
        if not cabs or not gabs:
            continue
        thr, gmed = _pct(cabs, 0.995), _pct(gabs, 0.50)
        ev_all, ev_iso, last = [], [], -10**18
        for t in common:
            if t - last < 60:
                continue
            cr = logret(cand, t, w)
            if cr is None or abs(cr) < thr:
                continue
            gr = logret(gold, t, w)
            if gr is None:
                continue
            sgn = expected_sign * (1 if cr > 0 else -1)
            ev_all.append((t, sgn))
            if abs(gr) <= gmed:
                ev_iso.append((t, sgn))
            last = t

        def blk(ev, fh):
            vals = [sgn * math.log(gold[t + fh] / gold[t]) for t, sgn in ev
                    if gold.get(t + fh) and gold.get(t)]
            if not vals:
                return {"n": 0}
            return {"n": len(vals), "same_dir_rate": sum(1 for v in vals if v > 0) / len(vals),
                    "mean_bp": sum(vals) / len(vals) * 1e4}

        report["spike_events"][str(w)] = {
            "threshold_bp": thr * 1e4,
            "all": {str(fh): blk(ev_all, fh) for fh in SPIKE_FH},
            "isolated_gold_quiet": {str(fh): blk(ev_iso, fh) for fh in SPIKE_FH}}

    # Goals 1b/1c: strong 20m gold trend; candidate behaviour over the last
    # 3 minutes (early confirmation / during a gold pullback). Sampled every
    # 60s; "strong" = top-quartile |20m gold return|, "meaningful" = at/above
    # the median absolute 3m return. Outcomes: gold next 5m and 20m.
    rows = []
    for t in common:
        if t % 60:
            continue
        g20, g3, c3 = logret(gold, t, 1200), logret(gold, t, 180), logret(cand, t, 180)
        a5, a20, b = gold.get(t + 300), gold.get(t + 1200), gold.get(t)
        if None in (g20, g3, c3) or not a5 or not a20 or not b or g20 == 0 or g3 == 0 or c3 == 0:
            continue
        rows.append((g20, g3, expected_sign * c3, math.log(a5 / b), math.log(a20 / b)))
    ep: dict = {}
    if len(rows) >= 100:
        thr20 = _pct([abs(r[0]) for r in rows], 0.75)
        medc3 = _pct([abs(r[2]) for r in rows], 0.50)
        medg3 = _pct([abs(r[1]) for r in rows], 0.50)
        strong = [r for r in rows if abs(r[0]) >= thr20]

        def cblk(sub, fi):
            if not sub:
                return {"n": 0}
            return {"n": len(sub),
                    "cont_rate": sum(1 for r in sub if (r[fi] > 0) == (r[0] > 0)) / len(sub),
                    "signed_mean_bp": sum(math.copysign(abs(r[fi]), r[0]) for r in sub) / len(sub) * 1e4}

        def pair(sub):
            return {"fut300": cblk(sub, 3), "fut1200": cblk(sub, 4)}

        def agree(r):
            return (r[2] > 0) == (r[0] > 0)
        ep["early_confirmation"] = {
            "base_strong": pair(strong),
            "agree_strong_mag": pair([r for r in strong if agree(r) and abs(r[2]) >= medc3]),
            "agree_weak_mag": pair([r for r in strong if agree(r) and abs(r[2]) < medc3]),
            "disagree_strong_mag": pair([r for r in strong if not agree(r) and abs(r[2]) >= medc3]),
            "disagree_weak_mag": pair([r for r in strong if not agree(r) and abs(r[2]) < medc3]),
        }
        pb = [r for r in strong if (r[1] > 0) != (r[0] > 0) and abs(r[1]) >= medg3]
        ep["pullback"] = {
            "base": pair(pb),
            "cand_holds_trend": pair([r for r in pb if agree(r)]),
            "cand_also_pulls_back": pair([r for r in pb if not agree(r)]),
        }
    report["early_pullback"] = ep

    # Non-overlapping pullback events: same strong-trend + gold-counter-move
    # definition, but accepted events are >=20m apart so samples do not
    # overlap (the honest effective sample size for the pullback split).
    ev_rows = []
    if len(rows) >= 100:
        thr20 = _pct([abs(r[0]) for r in rows], 0.75)
        medg3 = _pct([abs(r[1]) for r in rows], 0.50)
        last_ev = -10**18
        for t in common:
            if t % 60 or t - last_ev < 1200:
                continue
            g20, g3, c3 = logret(gold, t, 1200), logret(gold, t, 180), logret(cand, t, 180)
            a5, a20, b = gold.get(t + 300), gold.get(t + 1200), gold.get(t)
            if None in (g20, g3, c3) or not a5 or not a20 or not b or g20 == 0 or g3 == 0 or c3 == 0:
                continue
            if abs(g20) < thr20 or (g3 > 0) == (g20 > 0) or abs(g3) < medg3:
                continue
            ev_rows.append((g20, g3, expected_sign * c3, math.log(a5 / b), math.log(a20 / b)))
            last_ev = t

    def cblk2(sub, fi):
        if not sub:
            return {"n": 0}
        return {"n": len(sub),
                "cont_rate": sum(1 for r in sub if (r[fi] > 0) == (r[0] > 0)) / len(sub),
                "signed_mean_bp": sum(math.copysign(abs(r[fi]), r[0]) for r in sub) / len(sub) * 1e4}

    def agrees(r):
        return (r[2] > 0) == (r[0] > 0)

    report["pullback_nonoverlap"] = {
        "base": {"fut300": cblk2(ev_rows, 3), "fut1200": cblk2(ev_rows, 4)},
        "cand_holds_trend": {"fut300": cblk2([r for r in ev_rows if agrees(r)], 3),
                             "fut1200": cblk2([r for r in ev_rows if agrees(r)], 4)},
        "cand_also_pulls_back": {"fut300": cblk2([r for r in ev_rows if not agrees(r)], 3),
                                 "fut1200": cblk2([r for r in ev_rows if not agrees(r)], 4)},
    }
    return report


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--gold-dir", default="data/xau_1s_2026-06_12/XAUUSD_duka")
    ap.add_argument("--candidate-csv", required=True)
    ap.add_argument("--from", dest="date_from", default="2026-08-01")
    ap.add_argument("--to", dest="date_to", default="2026-08-31")
    ap.add_argument("--expected-sign", type=int, default=1, choices=(1, -1),
                    help="+1 candidate up = gold up expected (EURUSD/GBPUSD/AUDUSD); -1 inverse (DXY, USDJPY, USDCAD, USDCHF)")
    ap.add_argument("--clock-offset-seconds", type=int, default=0,
                    help="subtract from candidate timestamps (7200 for a UTC+2 file)")
    ap.add_argument("--label", default="CAND")
    ap.add_argument("--alignment-scan", action="store_true",
                    help="only scan clock shifts (best first) and exit; use the winner as --clock-offset-seconds=-shift")
    ap.add_argument("--json", dest="json_out", default="")
    args = ap.parse_args()

    gold = load_gold_1s(Path(args.gold_dir), args.date_from, args.date_to)
    cand = load_candidate_1s(Path(os.path.expanduser(args.candidate_csv)),
                             args.date_from, args.date_to, args.clock_offset_seconds)
    if args.alignment_scan:
        print(f"{args.label} clock-shift scan vs gold (shift s: true = file + s; "
              f"apply --clock-offset-seconds={-0})")
        ranked = estimate_time_shift(gold, cand, args.expected_sign)
        for shift, corr, n in ranked[:7]:
            print(f"  shift {shift:+6d}s corr={corr:+.3f} n={n:,} "
                  f"-> --clock-offset-seconds {-shift:+d}")
        return
    rep = analyse(gold, cand, args.expected_sign)
    rep.update({"label": args.label, "from": args.date_from, "to": args.date_to,
                "expected_sign": args.expected_sign,
                "gold_seconds": len(gold), "candidate_seconds": len(cand)})
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(rep, indent=2, ensure_ascii=False), encoding="utf-8")

    def pct(x):
        return f"{x:.1%}" if x is not None else "n/a"
    print(f"{args.label} vs XAUUSD {args.date_from}..{args.date_to} (expected sign {args.expected_sign:+d})")
    print(f"common seconds: {rep['common_seconds']:,}\n\nGoal 1 - confirmation (gold continuation):")
    for h, v in rep["goal1_confirmation"].items():
        b, a, d = v["base"], v["agree"], v["disagree"]
        print(f"  H={int(h):>4}s base {pct(b['cont_rate'])} (n={b['n']:,}) "
              f"agree {pct(a['cont_rate'])} (n={a['n']:,}) disagree {pct(d['cont_rate'])} (n={d['n']:,})")
    print("\nGoal 2 - lead-lag corr (sign-adjusted; compare both directions):")
    for k, v in rep["leadlag_corr"].items():
        print(f"  {k}: cand->gold {v['cand_to_gold']:+.4f} gold->cand {v['gold_to_cand']:+.4f} (n={v['n']:,})")
    print("\nGoal 2 - spike events (candidate spike -> gold next, expected direction):")
    for w, v in rep["spike_events"].items():
        cells = " | ".join(f"{fh}s {pct(v['all'][fh].get('same_dir_rate'))} "
                           f"{v['all'][fh].get('mean_bp', 0):+.2f}bp" for fh in map(str, SPIKE_FH))
        iso_n = v["isolated_gold_quiet"]["2"]["n"]
        print(f"  w={w}s (thr {v['threshold_bp']:.1f}bp) all: {cells} | isolated events: {iso_n}")
    ep = rep.get("early_pullback") or {}
    if ep:
        print("\nGoal 1b - early (3m) confirmation of a strong 20m gold trend:")
        for k, v in ep.get("early_confirmation", {}).items():
            f = v["fut1200"]
            print(f"  {k:<22} fut20m cont {pct(f.get('cont_rate'))} {f.get('signed_mean_bp', 0):+.1f}bp (n={f['n']:,})")
        print("Goal 1c - pullback behaviour (strong trend, gold counter-move 3m):")
        for k, v in ep.get("pullback", {}).items():
            f = v["fut1200"]
            print(f"  {k:<22} fut20m cont {pct(f.get('cont_rate'))} {f.get('signed_mean_bp', 0):+.1f}bp (n={f['n']:,})")
    pb = rep.get("pullback_nonoverlap") or {}
    if pb:
        print("Goal 1c-NONOVERLAP - pullback events >=20m apart (honest n):")
        for k, v in pb.items():
            f = v["fut1200"]
            print(f"  {k:<22} fut20m cont {pct(f.get('cont_rate'))} {f.get('signed_mean_bp', 0):+.1f}bp (n={f['n']:,})")


if __name__ == "__main__":
    main()
