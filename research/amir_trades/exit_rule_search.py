"""Search a family of exit rules for amir's losing single positions (fast version).

Each losing no-TP position: tick path (open..close+60 s) sampled to 10-second buckets
(last quote), exit-side price. A rule fires at the first bucket after entry where its
condition holds. A MATCH = rule time within 120 s of the real close time.
Chance baseline = same rule, same position, close time shifted by 2-4 days.
Choose on Sep-Oct, check on Nov-Dec (both reported for every rule).
"""
import bisect, calendar, json, random, sys
from datetime import datetime, timezone
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from load_trades import broker_to_utc_epoch, load_positions  # noqa: E402
from loser_exit_paths import load  # noqa: E402

MATCH_S = 120
BUCKET = 10
MA_NS = (6, 30, 60, 180, 360, 850)


def build_cases(ticks_dir):
    ts, bid, ask = load(ticks_dir)
    cases = []
    for p in load_positions(HERE / "ReportHistory-amir.csv"):
        if p.tp != 0 or p.profit >= 0:
            continue
        o = broker_to_utc_epoch(p.open_time)
        c = broker_to_utc_epoch(p.close_time)
        i0 = bisect.bisect_left(ts, o)
        i1 = bisect.bisect_right(ts, c + 60)
        buck = {}
        for i in range(i0, i1):
            buck[int(ts[i]) // BUCKET] = i
        sgn = 1 if p.side == "buy" else -1
        px = bid if p.side == "buy" else ask
        idx = [buck[k] for k in sorted(buck)]
        t = [ts[i] for i in idx]
        move = [sgn * (px[i] - p.open_price) for i in idx]
        mid = [(bid[i] + ask[i]) / 2.0 for i in idx]
        # running features
        mfe, mae = [], []
        hi = lo = None
        for m in move:
            hi = m if hi is None else max(hi, m)
            lo = m if lo is None else min(lo, m)
            mfe.append(hi)
            mae.append(lo)
        # prefix sums of mid for moving averages
        pref = [0.0]
        for v in mid:
            pref.append(pref[-1] + v)
        cases.append(dict(c=c, t=t, move=move, mid=mid, mfe=mfe, mae=mae, pref=pref,
                          month=datetime.fromtimestamp(t[0], tz=timezone.utc).month))
    return cases


def rule_conditions(cs):
    """Yield (name, predicate-over-index) pairs; returns list of first-hit indices."""
    n = len(cs["t"])
    t0 = cs["t"][0]
    move, mfe, mae, mid, pref, t = cs["move"], cs["mfe"], cs["mae"], cs["mid"], cs["pref"], cs["t"]
    out = {}

    def first(pred):
        for j in range(n):
            if pred(j):
                return j
        return None

    for k in range(-40, 11):
        out[f"level_move>={k}"] = first(lambda j, k=k: move[j] >= k)
    for N in range(10, 721, 10):
        out[f"time>={N}min"] = first(lambda j, N=N: t[j] - t0 >= N * 60)
    for d in range(2, 41):
        out[f"trail_from_mfe_{d}"] = first(lambda j, d=d: mfe[j] > 0 and mfe[j] - move[j] >= d)
    for r in range(1, 41):
        out[f"rebound_from_mae_{r}"] = first(lambda j, r=r: mae[j] < 0 and move[j] - mae[j] >= r)
    for N in MA_NS:
        out[f"ma{N}_cross_up"] = first(lambda j, N=N: j + 1 >= N and mid[j] >= (pref[j + 1] - pref[j + 1 - N]) / N)
    for usd in range(-200, 1, 5):
        out[f"usd>={usd}"] = first(lambda j, u=usd: move[j] * 0.01 * 100 >= u)
    return out


def main(ticks_dir="/tmp/ticks_csv"):
    cases = build_cases(ticks_dir)
    print(f"cases {len(cases)}  Sep-Oct {sum(c['month'] in (9, 10) for c in cases)}  Nov-Dec {sum(c['month'] in (11, 12) for c in cases)}", flush=True)
    rng = random.Random(7)
    shifts = [rng.uniform(2 * 86400, 4 * 86400) for _ in cases]
    names = None
    table = {}
    for ci, cs in enumerate(cases):
        conds = rule_conditions(cs)
        if names is None:
            names = list(conds)
        for name, j in conds.items():
            r = table.setdefault(name, dict(match=0, base=0, so=[0, 0], nd=[0, 0]))
            if j is None:
                continue
            tj = cs["t"][j]
            hit = abs(tj - cs["c"]) <= MATCH_S
            r["match"] += hit
            r["base"] += abs(tj - (cs["c"] + shifts[ci])) <= MATCH_S
            half = "so" if cs["month"] in (9, 10) else "nd"
            r[half][0] += hit
    for cs in cases:
        pass
    # counts per half (cases) for the denominators
    n_so = sum(c["month"] in (9, 10) for c in cases)
    n_nd = len(cases) - n_so
    rows = []
    for name, r in table.items():
        rows.append(dict(rule=name, match=r["match"], base=r["base"],
                         sepoct=(r["so"][0], n_so), novdec=(r["nd"][0], n_nd),
                         lift=r["match"] - r["base"]))
    rows.sort(key=lambda r: r["lift"], reverse=True)
    print(f"{'rule':24s} {'match':>6s} {'chance':>7s} {'lift':>5s}  sepoct   novdec", flush=True)
    for r in rows[:30]:
        print(f"{r['rule']:24s} {r['match']:6d} {r['base']:7d} {r['lift']:5d}  {r['sepoct'][0]:3d}/{r['sepoct'][1]:<3d}  {r['novdec'][0]:3d}/{r['novdec'][1]:<3d}", flush=True)
    out = HERE / "results" / "exit_rule_search.json"
    out.write_text(json.dumps({"cases": len(cases), "rules": len(rows), "results": rows}, indent=1), encoding="utf-8")
    print("wrote", out, flush=True)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "/tmp/ticks_csv")
