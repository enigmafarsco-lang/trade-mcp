#!/usr/bin/env python3
"""آمار روش ۱۰ فرزندی زیر همان فیلترهای مادر baseline. ORDERS=0.

ساختار ۱۰ فرزند ثابت است: ده کندل با بیشترین سود فرزند ‎۱x و ضریب‌های
‎۲x تا ‎۱۰x بر اساس قدرت کندل، با قانون ترتیبی فرزندها (اولین کندل
انتخاب‌شده‌ای که مادر در آن باز/سودده نباشد، بقیه‌ی فرزندهای همان
مادر را متوقف می‌کند). فیلترها روی مادر اعمال می‌شوند و اگر مادر حذف
شود، فرزندهایش هم حذف می‌شوند:

  بدون حذف | حذف ساعت بد | زنجیره‌ی ۳ ضرر + ‎۳۰۰۰ کندل | ساعت بد +
  زنجیره‌ی ۳ | قانون ۲ ضرر + ‎۲۰۰ کندل | قانون ۲ و بعد قانون ۳ |
  هر سه با هم.

خروجی هر ردیف: مادرهای باقی‌مانده، خالص مادرها، جمع فرزندها و سبد.

اجرا:
    python3 scripts/child_ten_filter_stats.py --mt5-csv "$CSV" --variants baseline
"""
from __future__ import annotations

import argparse
import bisect
import json
import math
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import champions_offline_report as cor  # noqa: E402
import child_no_return_analysis as cna  # noqa: E402

MAX_CANDLE = 220
CHILD_COUNT = 10
MULTIPLIERS_BY_STRENGTH = [10.0, 10.0, 9.0, 8.0, 7.0, 6.0, 5.0, 4.0, 3.0, 2.0]
SESSIONS = [("London", "Europe/London", time(8, 0)),
            ("NewYork", "America/New_York", time(8, 0))]


def load_data(a):
    if a.mt5_csv:
        csv_path = Path(a.mt5_csv).expanduser()
        bars, spreads, idx = cna.load_bars(csv_path)
        spec = cor.load_spec(csv_path, None)
        stt = csv_path.stat()
        return bars, spreads, idx, spec, f"{csv_path.resolve()}|{stt.st_size}|{int(stt.st_mtime)}", str(csv_path)
    if a.tick_file:
        tf = Path(a.tick_file).expanduser()
        bars, spreads, _m = cor.load_s1_ticks([tf])
        idx = [int(b[0]) for b in bars]
        spec = cor.load_spec(tf, None)
        stt = tf.stat()
        return bars, spreads, idx, spec, f"{tf.resolve()}|{stt.st_size}|{int(stt.st_mtime)}", f"tick file {tf.name}"
    ld = Path(a.logs_dir).expanduser()
    files = sorted(ld.glob(f"s1_ticks_{a.symbol}_*.jsonl*"))
    if not files:
        raise SystemExit(f"No s1_ticks_{a.symbol}_*.jsonl in {ld}")
    bars, spreads, _m = cor.load_s1_ticks(files)
    idx = [int(b[0]) for b in bars]
    spec = cor.load_spec(files[0], None)
    sig = "logs|" + "|".join(f"{f.name}:{f.stat().st_size}" for f in files)
    return bars, spreads, idx, spec, sig, f"{len(files)} tick-log files in {ld}"


def rel_bucket(ts, tz_name, open_time):
    tz = ZoneInfo(tz_name)
    local = datetime.fromtimestamp(float(ts), tz=timezone.utc).astimezone(tz)
    open_dt = datetime(local.year, local.month, local.day,
                       open_time.hour, open_time.minute, tzinfo=tz)
    return int(math.floor((float(ts) - open_dt.timestamp()) / 3600.0))


WINTER_REF = date(2026, 12, 15)  # reference dates for clock conversion (DST differs by season)
SUMMER_REF = date(2026, 7, 15)


def clock_window(tz_name, open_time, b, ref, offset_h):
    """Clock window of session-relative bucket b (one hour wide).
    offset_h=None -> the session's own local clock (London or New York);
    otherwise a fixed UTC offset in hours (0 = UTC, 3.5 = Tehran)."""
    s = datetime(ref.year, ref.month, ref.day, open_time.hour, open_time.minute,
                 tzinfo=ZoneInfo(tz_name)) + timedelta(hours=b)
    if offset_h is not None:
        s = s.astimezone(timezone.utc) + timedelta(hours=offset_h)
    e = s + timedelta(hours=1)
    return f"{s:%H:%M}-{e:%H:%M}"


def max_drawdown(trades):
    """Max peak-to-trough drop (USD) of the cumulative basket net, in open-time order.
    Approximation: trades are treated as sequential (overlaps are not re-marked)."""
    eq = peak = dd = 0.0
    for t in sorted(trades, key=lambda x: float(x["opened_at"])):
        eq += t["net_after_cost_usd"] + t["_child_usd"]
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return round(dd, 2)


def apply_cooldown(trades, trigger_n, cooldown):
    cur = 0
    sid = 0
    for t in trades:
        if not t["_won"]:
            if cur == 0:
                sid += 1
            cur += 1
            t["_sid"] = sid
            t["_spos"] = cur
        else:
            cur = 0
            t["_sid"] = 0
            t["_spos"] = 0
    members = {}
    for t in trades:
        if t["_sid"]:
            members.setdefault(t["_sid"], []).append(t)
    trig = [ms[trigger_n - 1]["_close_idx"] for ms in members.values() if len(ms) >= trigger_n]
    kept, skipped = [], []
    for t in trades:
        (skipped if any(0 < t["_open_idx"] - ci <= cooldown for ci in trig) else kept).append(t)
    return kept, skipped, len(trig)


def main():
    ap = argparse.ArgumentParser(description="Ten-children stats under baseline mother filters (ORDERS=0)")
    ap.add_argument("--mt5-csv", default=None)
    ap.add_argument("--logs-dir", default=None)
    ap.add_argument("--tick-file", default=None)
    ap.add_argument("--symbol", default="XAUUSD_i")
    ap.add_argument("--variants", nargs="*", default=["baseline"])
    ap.add_argument("--capital", type=float, default=1000.0)
    ap.add_argument("--risk-pct", type=float, default=1.5)
    ap.add_argument("--commission", type=float, default=7.0)
    ap.add_argument("--cache", default="champions_studio_cache.json")
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--min-r", type=float, default=0.0)
    ap.add_argument("--min-bucket-n", type=int, default=5)
    ap.add_argument("--start", default=None, help="YYYY-MM-DD: only mothers opened on/after this date")
    ap.add_argument("--end", default=None, help="YYYY-MM-DD: only mothers opened before this date")
    ap.add_argument("--since-hours", type=float, default=0.0,
                    help="keep only mothers opened in the last N hours of the CSV "
                         "(anchored to the CSV's last bar; prints that bar time)")
    ap.add_argument("--warm-days", type=float, default=0.0,
                    help="with --start: replay only from (start - N days) instead of the whole CSV "
                         "(engine needs ~2 weeks of context; 21 is safe). 0 = whole CSV")
    ap.add_argument("--broker-winter", type=float, default=2.0,
                    help="MT5 server offset from UTC in December (check TimeCurrent()-TimeGMT() on the terminal)")
    ap.add_argument("--broker-summer", type=float, default=3.0,
                    help="MT5 server offset from UTC in July")
    ap.add_argument("--learn-start", default=None,
                    help="YYYY-MM-DD: layout + bad buckets learned only from mothers opened on/after this date")
    ap.add_argument("--learn-end", default=None,
                    help="YYYY-MM-DD: layout + bad buckets learned only from mothers opened before this date "
                         "(out-of-sample: learn on the past, test with --start)")
    ap.add_argument("--trades-file", default=None,
                    help="JSON: reuse replayed trades when its signature matches, else replay and save here")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    if sum(bool(x) for x in (a.mt5_csv, a.logs_dir, a.tick_file)) != 1:
        raise SystemExit("give exactly one of --mt5-csv, --logs-dir or --tick-file")
    bars, spreads, idx, spec, data_sig, source = load_data(a)
    print(f"{len(bars):,} M1 bars loaded ({source})", file=sys.stderr)
    a.full_median_close = sorted(b[4] for b in bars)[len(bars) // 2] if bars else None
    if a.start and a.warm_days > 0:
        warm_ts = datetime.fromisoformat(a.start).replace(tzinfo=timezone.utc).timestamp() - a.warm_days * 86400.0
        i0 = bisect.bisect_left(idx, warm_ts)
        bars, spreads, idx = bars[i0:], spreads[i0:], idx[i0:]
        print(f"  warm-up: replay from {datetime.fromtimestamp(warm_ts, tz=timezone.utc):%Y-%m-%d} "
              f"({len(bars):,} bars), mothers kept from {a.start}", file=sys.stderr)

    trades = {}
    if not a.no_cache:
        trades = cna.trades_from_cache(data_sig, a.variants, Path(a.cache))
        for v in trades:
            print(f"  {v}: {len(trades[v])} trades from studio cache", file=sys.stderr)
    sig_full = f"{data_sig}|cap={a.capital}|risk={a.risk_pct}|comm={a.commission}|warm={a.warm_days}"
    tfile = Path(a.trades_file).expanduser() if a.trades_file else None
    if tfile and tfile.exists():
        blob = json.loads(tfile.read_text(encoding="utf-8"))
        if blob.get("sig") == sig_full:
            for v in a.variants:
                if v in blob.get("trades", {}):
                    trades[v] = blob["trades"][v]
            print(f"  trades reused from {tfile}: {sorted(trades)}", file=sys.stderr)
    missing = [v for v in a.variants if v not in trades]
    if missing:
        trades.update(cna.trades_by_replay(bars, spreads, spec, missing, a))
        if tfile:
            blob = {"sig": sig_full, "trades": {v: trades[v] for v in a.variants if v in trades}}
            tfile.write_text(json.dumps(blob), encoding="utf-8")
            print(f"  trades saved to {tfile}", file=sys.stderr)

    report = {"source": source, "variants": {}}
    for name in a.variants:
        moms = []
        for t in trades.get(name, []):
            e = dict(t)
            e["_open_idx"] = bisect.bisect_left(idx, int(t["opened_at"]))
            e["_close_idx"] = bisect.bisect_right(idx, int(t["closed_at"])) - 1
            e["_won"] = t["net_after_cost_usd"] > 0
            for sname, tz_name, open_time in SESSIONS:
                e[f"_rel_{sname}"] = rel_bucket(t["opened_at"], tz_name, open_time)
            got = cna.r_path(bars, idx, t)
            stop = t["initial_stop_dist_price"]
            vol = t.get("volume") or 0.0
            if got:
                oi, path = got
                e["_oi"] = oi
                e["_path"] = path
            else:
                e["_oi"] = e["_open_idx"]
                e["_path"] = None
            e["_vol"] = vol
            e["_conv"] = (t["initial_risk_usd"] / (stop * vol)) if vol and stop else 100.0
            moms.append(e)
        moms.sort(key=lambda t: t["opened_at"])
        # --since-hours: layout / bad buckets / cooldown are learned on the FULL
        # sample (same as the live trader's layout); only the reported rows are
        # restricted to the window.
        win_lo = None
        if a.since_hours and a.since_hours > 0:
            anchor = float(bars[-1][0]) + 60.0  # end of the last closed M1 bar
            win_lo = anchor - a.since_hours * 3600.0
            print(f"  since-hours {a.since_hours:g}: window "
                  f"{datetime.fromtimestamp(win_lo, tz=timezone.utc):%Y-%m-%d %H:%M} .. "
                  f"{datetime.fromtimestamp(anchor, tz=timezone.utc):%Y-%m-%d %H:%M} UTC "
                  f"(CSV last bar)", file=sys.stderr)

        def in_win(t):
            return win_lo is None or float(t["opened_at"]) >= win_lo
        all_moms = list(moms)
        if a.start or a.end:
            lo = datetime.fromisoformat(a.start).replace(tzinfo=timezone.utc).timestamp() if a.start else 0
            hi = datetime.fromisoformat(a.end).replace(tzinfo=timezone.utc).timestamp() if a.end else float("inf")
            moms = [m for m in moms if lo <= float(m["opened_at"]) < hi]
            print(f"  window {a.start}..{a.end}: {len(moms)} mothers kept", file=sys.stderr)
        learn_moms = moms
        if a.learn_start or a.learn_end:
            llo = datetime.fromisoformat(a.learn_start).replace(tzinfo=timezone.utc).timestamp() if a.learn_start else 0
            lhi = datetime.fromisoformat(a.learn_end).replace(tzinfo=timezone.utc).timestamp() if a.learn_end else float("inf")
            learn_moms = [m for m in all_moms if llo <= float(m["opened_at"]) < lhi]
            print(f"  learn window {a.learn_start or 'start'}..{a.learn_end or 'end'}: {len(learn_moms)} mothers "
                  f"-> layout + bad buckets (test window {a.start or 'start'}..{a.end or 'end'}: {len(moms)} mothers)",
                  file=sys.stderr)

        def child_net_1x(m, x):
            j = m["_oi"] + x
            sc = (spreads[j] if j < len(spreads) else 0.30) * m["_vol"] * m["_conv"]
            return (m["_path"][-1] - m["_path"][x]) * m["initial_risk_usd"] - sc

        tot = {}
        for m in learn_moms:
            if not m["_path"]:
                continue
            last = len(m["_path"]) - 1
            for x in range(1, min(last, MAX_CANDLE + 1)):
                if m["_path"][x] <= a.min_r:
                    continue
                s, n = tot.get(x, (0.0, 0))
                tot[x] = (s + child_net_1x(m, x), n + 1)
        ranked = sorted(tot.items(), key=lambda kv: kv[1][0], reverse=True)
        chosen = [(x, s, n) for x, (s, n) in ranked[:CHILD_COUNT]]
        assignment = {x: mm for (x, _s, _n), mm in zip(chosen, MULTIPLIERS_BY_STRENGTH)}
        candles_sorted = sorted(assignment)

        for m in all_moms:  # children for every mother: learning may use mothers outside the test window
            if not m["_path"]:
                m["_child_usd"] = 0.0
                m["_child_entries"] = 0
                m["_child_gp"] = 0.0
                m["_child_gl"] = 0.0
                m["_child_won"] = 0
                m["_child_lost"] = 0
                continue
            last = len(m["_path"]) - 1
            blocked = False
            usd = 0.0
            entries = 0
            gp = 0.0
            gl = 0.0
            won = 0
            lost = 0
            for x in candles_sorted:
                if blocked:
                    continue
                if x < last and m["_path"][x] > a.min_r:
                    one = assignment[x] * child_net_1x(m, x)
                    usd += one
                    entries += 1
                    if one > 0:
                        gp += one
                        won += 1
                    elif one < 0:
                        gl += one
                        lost += 1
                else:
                    blocked = True
            m["_child_usd"] = round(usd, 2)
            m["_child_entries"] = entries
            m["_child_gp"] = round(gp, 2)
            m["_child_gl"] = round(gl, 2)
            m["_child_won"] = won
            m["_child_lost"] = lost

        # bad session-relative buckets on all mothers (dollar net < 0)
        bad = {}
        bad_b = {}
        for sname, _tz, _ot in SESSIONS:
            stats = {}
            stats_b = {}
            for t in learn_moms:
                k = t[f"_rel_{sname}"]
                d = stats.setdefault(k, [0, 0.0])
                d[0] += 1
                d[1] += t["net_after_cost_usd"]
                db = stats_b.setdefault(k, [0, 0.0])
                db[0] += 1
                db[1] += t["net_after_cost_usd"] + t["_child_usd"]
            bad[sname] = {b for b, (n, net) in stats.items() if net < 0 and n >= a.min_bucket_n}
            bad_b[sname] = {b for b, (n, net) in stats_b.items() if net < 0 and n >= a.min_bucket_n}

        # per-bucket table over ALL mothers, before any filter: exactly what the bad-hour rule would remove
        bucket_out = {}
        for sname, tz_name, open_time in SESSIONS:
            agg = {}
            for t in moms:
                d = agg.setdefault(t[f"_rel_{sname}"], {"n": 0, "bwin": 0, "mnet": 0.0, "cnet": 0.0, "bgp": 0.0, "bgl": 0.0})
                bt = t["net_after_cost_usd"] + t["_child_usd"]
                d["n"] += 1
                d["mnet"] += t["net_after_cost_usd"]
                d["cnet"] += t["_child_usd"]
                if bt > 0:
                    d["bwin"] += 1
                    d["bgp"] += bt
                else:
                    d["bgl"] += bt
            print(f"\n===== {name}: {sname} hour buckets (all {len(moms)} mothers, BEFORE any filter) =====")
            print(f"  {'bkt':>4} {'local '+sname:<22} {'trades':>6} {'basketWin%':>10} {'mNet$':>10} {'childNet$':>10} "
                  f"{'basketNet$':>11} {'profit$':>10} {'loss$':>10} | {'UTC Dec':<11} {'UTC Jul':<11} | {'broker Dec':<11} {'broker Jul':<11} | {'Tehran':<11}")
            out = []
            for b in sorted(agg):
                d = agg[b]
                n = d["n"]
                bnet = round(d["bgp"] + d["bgl"], 2)
                wpct = round(100.0 * d["bwin"] / n, 1) if n else 0.0
                loc = clock_window(tz_name, open_time, b, WINTER_REF, None)
                u_w = clock_window(tz_name, open_time, b, WINTER_REF, 0.0)
                u_s = clock_window(tz_name, open_time, b, SUMMER_REF, 0.0)
                b_w = clock_window(tz_name, open_time, b, WINTER_REF, a.broker_winter)
                b_s = clock_window(tz_name, open_time, b, SUMMER_REF, a.broker_summer)
                teh = clock_window(tz_name, open_time, b, WINTER_REF, 3.5)
                print(f"  {b:>4} {loc:<22} {n:>6} {wpct:>9.1f}% {d['mnet']:>+10.2f} {d['cnet']:>+10.2f} "
                      f"{bnet:>+11.2f} {d['bgp']:>+10.2f} {d['bgl']:>+10.2f} | {u_w:<11} {u_s:<11} | {b_w:<11} {b_s:<11} | {teh:<11}")
                out.append({"bucket": b, "local": loc, "trades": n, "basket_won": d["bwin"], "basket_win_pct": wpct,
                            "mother_net": round(d["mnet"], 2), "child_net": round(d["cnet"], 2), "basket_net": bnet,
                            "basket_profit": round(d["bgp"], 2), "basket_loss": round(d["bgl"], 2),
                            "utc_dec": u_w, "utc_jul": u_s, "broker_dec": b_w, "broker_jul": b_s, "tehran": teh})
            bucket_out[sname] = out
        report.setdefault("bucket_table", {})[name] = bucket_out
        print(f"  notes: UTC = CSV clock (ExportSymbolsM1 already converted server time to UTC). "
              f"broker = UTC+{a.broker_winter:g} (Dec) / UTC+{a.broker_summer:g} (Jul); verify on terminal. Tehran = UTC+3:30 fixed.")

        bad_sets = bad

        def is_bad(t):
            return any(t[f"_rel_{sname}"] in bad[sname] for sname, _tz, _ot in SESSIONS)

        def is_bad_b(t):
            return any(t[f"_rel_{sname}"] in bad_b[sname] for sname, _tz, _ot in SESSIONS)

        kept_chain3, skipped_chain3, _tg = apply_cooldown(list(moms), 3, 3000)
        chain3_skip_ids = {id(t) for t in skipped_chain3}
        kept_rule2, _sk2, _tg2 = apply_cooldown(list(moms), 2, 200)
        kept_combo, _skc, _tgc = apply_cooldown(list(kept_rule2), 3, 3000)
        combo_ids = {id(t) for t in kept_combo}

        variants = [
            ("no_filter", moms),
            ("bad_hour_only", [t for t in moms if not is_bad(t)]),
            ("bad_hour_basket", [t for t in moms if not is_bad_b(t)]),
            ("chain3_only", [t for t in moms if id(t) not in chain3_skip_ids]),
            ("bad_plus_chain3", [t for t in moms if not is_bad(t) and id(t) not in chain3_skip_ids]),
            ("rule2_only", kept_rule2),
            ("rule2_then_rule3", kept_combo),
            ("bad_plus_rule2_rule3", [t for t in moms if not is_bad(t) and id(t) in combo_ids]),
        ]

        if win_lo is not None:
            variants = [(lbl, [t for t in kept if in_win(t)]) for lbl, kept in variants]
            print(f"  mothers in window: {sum(1 for t in moms if in_win(t))} of {len(moms)}", file=sys.stderr)

        rows = []
        base_basket = None
        for label, kept in variants:
            mgp = round(sum(t["net_after_cost_usd"] for t in kept if t["net_after_cost_usd"] > 0), 2)
            mgl = round(sum(t["net_after_cost_usd"] for t in kept if t["net_after_cost_usd"] <= 0), 2)
            mnet = round(mgp + mgl, 2)
            cgp = round(sum(t["_child_gp"] for t in kept), 2)
            cgl = round(sum(t["_child_gl"] for t in kept), 2)
            cusd = round(cgp + cgl, 2)
            basket = round(mnet + cusd, 2)
            if base_basket is None:
                base_basket = basket
            mwon = sum(1 for t in kept if t["net_after_cost_usd"] > 0)
            mlost = len(kept) - mwon
            cwon = sum(t["_child_won"] for t in kept)
            clost = sum(t["_child_lost"] for t in kept)
            rows.append({"row": label, "kept_mothers": len(kept),
                         "mother_won": mwon, "mother_lost": mlost,
                         "mother_win_pct": round(100.0 * mwon / len(kept), 1) if kept else 0.0,
                         "mother_pf": round(mgp / -mgl, 4) if mgl else None,
                         "child_won": cwon, "child_lost": clost,
                         "child_win_pct": round(100.0 * cwon / (cwon + clost), 1) if (cwon + clost) else 0.0,
                         "child_pf": round(cgp / -cgl, 4) if cgl else None,
                         "basket_pf": round((mgp + cgp) / -(mgl + cgl), 4) if (mgl + cgl) else None,
                         "basket_win_pct": round(100.0 * (mwon + cwon) / (len(kept) + cwon + clost), 1) if (len(kept) + cwon + clost) else 0.0,
                         "mother_gross_profit": mgp, "mother_gross_loss": mgl, "mothers_net": mnet,
                         "child_entries": sum(t["_child_entries"] for t in kept),
                         "child_gross_profit": cgp, "child_gross_loss": cgl, "children_usd": cusd,
                         "total_gross_profit": round(mgp + cgp, 2),
                         "total_gross_loss": round(mgl + cgl, 2),
                         "basket": basket,
                         "delta_vs_no_filter": round(basket - base_basket, 2),
                         "basket_max_dd": max_drawdown(kept)})
        report["variants"][name] = {
            "mothers": len(moms),
            "children_arrangement": [{"candle": x, "mult": assignment[x]} for x in candles_sorted],
            "bad_buckets": {k: sorted(v) for k, v in bad.items()},
            "bad_buckets_basket": {k: sorted(v) for k, v in bad_b.items()},
            "rows": rows,
        }

        if a.since_hours and a.since_hours > 0:
            print(f"\n===== {name}: TRADE LIST (last {a.since_hours:g}h of CSV) =====")
            print(f"  {'open UTC':<17} {'Tehran':<17} {'mother net$':>12} "
                  f"{'bad-hour':>9} {'child entries':>13} {'child net$':>11}  status")
            for m in [m for m in moms if in_win(m)]:
                ut = datetime.fromtimestamp(float(m["opened_at"]), tz=timezone.utc)
                th = ut.astimezone(ZoneInfo("Asia/Tehran"))
                bad_hit = any(m[f"_rel_{sn}"] in bad_sets[sn] for sn, _tz, _ot in SESSIONS)
                st = "SKIPPED bad-hour" if bad_hit else "traded"
                print(f"  {ut:%m-%d %H:%M}        {th:%m-%d %H:%M}        "
                      f"{m['net_after_cost_usd']:>+12.2f} {'yes' if bad_hit else 'no':>9} "
                      f"{m['_child_entries']:>13} {m['_child_usd']:>+11.2f}  {st}")
            print("  (times: CSV clock treated as UTC, same convention as the layout)")

        print(f"\n===== {name}: {len(moms)} mothers | ten children (sequential) =====")
        for r in rows:
            print(f"  [{r['row']}] basket PF={r['basket_pf']} win%={r['basket_win_pct']} | mothers PF={r['mother_pf']} win%={r['mother_win_pct']} | children PF={r['child_pf']} win%={r['child_win_pct']}")
        print("arrangement:", ", ".join(f"c{x}:{assignment[x]:.0f}x" for x in candles_sorted))
        print(f"bad buckets London {sorted(bad['London'])} | NewYork {sorted(bad['NewYork'])}")
        print(f"bad buckets, BASKET rule London {sorted(bad_b['London'])} | NewYork {sorted(bad_b['NewYork'])}")
        print("  basket max drawdown $ (time order): " + " | ".join(f"{r['row']} {r['basket_max_dd']:.2f}" for r in rows))
        print(f"  {'row':<22} {'kept':>5} {'momProfit':>11} {'momLoss':>11} {'momNet':>11} "
              f"{'childProfit':>12} {'childLoss':>12} {'childNet':>12} {'totProfit':>12} {'totLoss':>12} {'basket':>12}")
        for r in rows:
            print(f"  {r['row']:<22} {r['kept_mothers']:>5} {r['mother_gross_profit']:>+11.2f} "
                  f"{r['mother_gross_loss']:>+11.2f} {r['mothers_net']:>+11.2f} "
                  f"{r['child_gross_profit']:>+12.2f} {r['child_gross_loss']:>+12.2f} {r['children_usd']:>+12.2f} "
                  f"{r['total_gross_profit']:>+12.2f} {r['total_gross_loss']:>+12.2f} {r['basket']:>+12.2f}")

    if a.out:
        Path(a.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nwrote {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
