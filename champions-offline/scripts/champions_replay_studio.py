#!/usr/bin/env python3
"""Offline Champions Replay Studio — a read-only web chart of the champion algorithm.

Replays the champion engine (baseline + pyramid_1r) on YOUR recorded data and draws
a candlestick chart with every trade marked: filled dot = entry, hollow dot = exit,
dashed span in the side's colour, and a $P&L label. Click a trade to inspect it.

Data sources (pick one):
  --mt5-csv  /path/to/xauusd_m1_year.csv     (your MT5 export, a full year)
  --logs-dir ~/trade-mcp-live/logs           (recorded s1_ticks_*.jsonl)

Default view (the latest researched algorithm, on baseline mothers):
  ten children (lot multipliers 10,10,9,8,7,6,5,4,3,2 x mother, assigned to
  the strongest entry candles; sequential rule: the first selected candle
  where the mother is closed or not in floating profit cancels her later
  children), bad session-relative hour buckets removed, and a loss-chain
  cooldown (3 straight losses -> skip entries for 3000 candles). The panel
  starts switched ON with these defaults; untick / "حالت عادی" restores the
  plain mother view. Pyramid-family variants are replayed with the honest
  volume-weighted leg accounting (lab_pyr_true_pnl, commit 8ca8245); the
  baseline champion engine itself is untouched.

Zero third-party dependencies (Python stdlib + the vendored engine). ORDERS=0.
The chart appears immediately; trades stream in as the replay finishes and are
cached, so the next launch is instant.

    python3 scripts/champions_replay_studio.py --mt5-csv "$CSV" --port 8796
then open the printed URL. Bind 0.0.0.0 so it also works through a proxy/preview.
"""
from __future__ import annotations

import argparse
import bisect
import os
import json
import math
import re
import sys
import threading
import time
from datetime import datetime, time as dtime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import champions_offline_report as cor  # noqa: E402  (sets up KIT/snapshot paths)
import champions_live_trader as lt  # noqa: E402  (live demo trading engine)

TF_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "H1": 3600}
STUDIO_CACHE = "champions_studio_cache.json"
DATA_DIR = ROOT / "data_in"  # files copied in from the page land here
CHILD_MAX_CANDLE = 220
CHILD_MULTS_10 = [10.0, 10.0, 9.0, 8.0, 7.0, 6.0, 5.0, 4.0, 3.0, 2.0]
# Default algorithm shown on load: ten children + bad-hour removal +
# 3-loss chain cooldown (3000 candles), on baseline mothers.
ALGO_DEFAULT_CHILDREN = 10
ALGO_DEFAULT_CHAIN3_CANDLES = 3000
# Bump when the replay accounting changes so stale cached results (e.g.
# pre-fix pyramid accounting) are never reused silently.
ENGINE_REV = "truepnl1"
SESSION_DEFS = [("London", "Europe/London", dtime(8, 0)),
                ("NewYork", "America/New_York", dtime(8, 0))]


def default_mults(n):
    """Default lot multipliers by candle strength (strongest first)."""
    return list(CHILD_MULTS_10[:n])


def aggregate(bars, sec):
    out, cur, key = [], None, None
    for b in bars:
        ts = int(b[0]); k = ts // sec * sec
        o, h, l, c = b[1], b[2], b[3], b[4]
        if k != key:
            if cur is not None:
                out.append(cur)
            cur = [k, round(o, 2), round(h, 2), round(l, 2), round(c, 2)]; key = k
        else:
            cur[2] = max(cur[2], round(h, 2)); cur[3] = min(cur[3], round(l, 2)); cur[4] = round(c, 2)
    if cur is not None:
        out.append(cur)
    return out


def monthly_breakdown(trades):
    buckets = {}
    for t in trades:
        key = time.strftime("%Y-%m", time.gmtime(t["closed_at"]))
        d = buckets.setdefault(key, {"n": 0, "net": 0.0, "wins": 0, "pyr": 0})
        d["n"] += 1; d["net"] += t["net_after_cost_usd"]
        d["wins"] += 1 if t["net_after_cost_usd"] > 0 else 0
        d["pyr"] += 1 if t.get("legs_count", 1) > 1 else 0
    rows = []
    for k in sorted(buckets):
        d = buckets[k]
        rows.append({"month": k, "n": d["n"], "net": round(d["net"], 2),
                     "wr": round(100.0 * d["wins"] / d["n"], 1) if d["n"] else 0, "pyr": d["pyr"]})
    return rows


class Studio:
    def __init__(self, a):
        self.a = a
        self.symbol = a.symbol
        self.capital = a.capital
        self.risk = a.risk_pct
        self.commission = a.commission
        self.variants = list(a.variants)
        self.results = {}
        self.status = {v: {"state": "queued"} for v in self.variants}
        self.lock = threading.Lock()
        self.data_path = None
        self.data_sig = ""
        self.bar_ts = []
        self._gen = 0
        self._load_data()
        self.min_h1_atr = a.min_h1_atr
        if self.min_h1_atr is None:
            self.min_h1_atr = 5.0 if "XAU" in self.symbol.upper() else self.median_close * 0.0015
        self.candles = {tf: aggregate(self.bars, sec) for tf, sec in TF_SECONDS.items()}
        self.default_tf = "M15" if len(self.bars) > 60000 else "M5"
        self._load_caches()
        self.pending = [v for v in self.variants if v not in self.results]
        self.t0 = time.time()
        self.live = LiveController(self, a)

    def _load_data(self):
        a = self.a
        if a.mt5_csv:
            p = Path(a.mt5_csv).expanduser()
            if not p.exists():
                raise SystemExit(f"CSV not found: {p}")
            self.bars, self.spreads, meta = cor.load_m1_any(p, 0.30)
            self.spec = cor.load_spec(p, a.spec)
            self.data_path = p
            st = p.stat()
            self.data_sig = f"{p.resolve()}|{st.st_size}|{int(st.st_mtime)}"
            self.source = f"MT5 CSV: {p.name}"
        elif a.logs_dir:
            ld = Path(a.logs_dir).expanduser()
            files = sorted(ld.glob(f"s1_ticks_{self.symbol}_*.jsonl*"))
            if not files:
                raise SystemExit(f"No s1_ticks_{self.symbol}_*.jsonl in {ld}")
            self.bars, self.spreads, meta = cor.load_s1_ticks(files)
            self.spec = cor.load_spec(files[0], a.spec)
            self.data_path = ld
            self.data_sig = "logs|" + "|".join(f"{f.name}:{f.stat().st_size}" for f in files)
            self.source = f"recorded ticks: {len(files)} files"
        else:
            # Booted without data: the page opens and the CSV is copied in
            # from the data bar (POST /api/load), like the wave studio.
            self.bars, self.spreads = [], []
            self.spec = dict(cor.DEFAULT_SPEC)
            self.data_path = None
            self.data_sig = "empty"
            self.source = "no data yet - choose a CSV file above"
            self.median_close = 2600.0
            self.range = [0, 0]
            self.bar_ts = []
            return
        if not self.bars:
            raise SystemExit("No bars loaded.")
        self.bar_ts = [int(b[0]) for b in self.bars]
        self.median_close = sorted(b[4] for b in self.bars)[len(self.bars) // 2]
        self.range = [int(self.bars[0][0]), int(self.bars[-1][0])]

    # ---- caches -----------------------------------------------------------
    def _key(self, name):
        return json.dumps({"sig": self.data_sig, "variant": name, "capital": self.capital,
                           "risk": self.risk, "commission": self.commission,
                           "engine_rev": ENGINE_REV,
                           "min_h1_atr": self.min_h1_atr}, sort_keys=True)

    def _load_caches(self):
        # 1) reuse the offline report's whole-list cache if it matches
        try:
            p = Path("champions_year_cache.json")
            if p.exists() and self.data_path is not None and self.data_path.is_file():
                d = json.loads(p.read_text())
                k = d.get("key", {})
                st = self.data_path.stat()
                if (k.get("file") == str(self.data_path.resolve()) and k.get("size") == st.st_size
                        and k.get("mtime") == int(st.st_mtime) and k.get("capital") == self.capital
                        and k.get("risk") == self.risk and k.get("commission") == self.commission):
                    for r in d.get("results", []):
                        if r["variant"] in self.variants:
                            if "pyr" in r["variant"]:
                                # Pre-fix caches marked every pyramid leg at the
                                # mother's entry (commit 8ca8245: gross overstated
                                # 126-324%). Never reuse them; recompute honestly.
                                continue
                            self.results[r["variant"]] = {"summary": r["summary"], "trades": r["trades"]}
                            self.status[r["variant"]] = {"state": "done", "elapsed": r.get("elapsed", 0), "from": "report-cache"}
        except Exception:
            pass
        # 2) studio per-variant cache
        try:
            p = Path(STUDIO_CACHE)
            if p.exists():
                d = json.loads(p.read_text())
                for name in self.variants:
                    if name in self.results:
                        continue
                    r = d.get(self._key(name))
                    if r:
                        self.results[name] = r
                        self.status[name] = {"state": "done", "elapsed": r.get("elapsed", 0), "from": "studio-cache"}
        except Exception:
            pass

    def _save_cache(self, name):
        try:
            p = Path(STUDIO_CACHE)
            d = json.loads(p.read_text()) if p.exists() else {}
            d[self._key(name)] = self.results[name]
            p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    # ---- replay -----------------------------------------------------------
    def start(self):
        if self.pending and self.bars:
            threading.Thread(target=self._worker, args=(self._gen,), daemon=True).start()

    def _worker(self, gen=0):
        for name in list(self.pending):
            if gen != self._gen:
                return  # data switched under us; the new worker owns the run
            with self.lock:
                self.status[name] = {"state": "running", "started": time.time()}
            try:
                kw = dict(spec=self.spec, enable_accel_engines=False, risk_pct=self.risk,
                          min_h1_atr=self.min_h1_atr, initial_capital_usd=self.capital)
                knobs = dict(cor.VARIANTS[name])
                if knobs.get("lab_pyr_step_r") is not None and not knobs.get("lab_pyr_true_pnl"):
                    # Honest pyramid accounting (commit 8ca8245 / re-measured in
                    # 337aafd): legs must be valued at their own entries
                    # (volume-weighted), not marked at the mother's entry.
                    knobs["lab_pyr_true_pnl"] = True
                factory = (lambda: cor.LabChampions(**kw, **knobs)) if knobs else (lambda: cor.ChampionsPaperEngine(**kw))
                t0 = time.time()
                res = cor.replay(self.bars, self.spreads, engine_factory=factory, commission_per_lot=self.commission)
                if gen != self._gen:
                    return  # data switched mid-replay; discard the stale result
                el = round(time.time() - t0, 1)
                with self.lock:
                    self.results[name] = {"summary": res.summary, "trades": res.trades, "elapsed": el}
                    self.status[name] = {"state": "done", "elapsed": el}
                self._save_cache(name)
            except Exception as e:  # noqa: BLE001
                with self.lock:
                    self.status[name] = {"state": "error", "error": str(e)}

    # ---- data copy-in / region selection ----------------------------------
    def switch_data(self, path: Path, source_label: str | None = None) -> dict:
        """A CSV copied in from the page becomes the new data; variants replay."""
        bars, spreads, meta = cor.load_m1_any(path, 0.30)
        if not bars:
            raise ValueError("no usable bars parsed from that file")
        spec = cor.load_spec(path, getattr(self.a, "spec", None))
        st = path.stat()
        with self.lock:
            self._gen += 1
            self.bars, self.spreads, self.spec = bars, spreads, spec
            self.bar_ts = [int(b[0]) for b in bars]
            self.data_path = path
            self.data_sig = f"{path.resolve()}|{st.st_size}|{int(st.st_mtime)}"
            self.source = source_label or f"MT5 CSV: {path.name}"
            self.median_close = sorted(b[4] for b in bars)[len(bars) // 2]
            self.range = [int(bars[0][0]), int(bars[-1][0])]
            if getattr(self.a, "min_h1_atr", None) is None:
                self.min_h1_atr = 5.0 if "XAU" in self.symbol.upper() else self.median_close * 0.0015
            self.candles = {tf: aggregate(self.bars, sec) for tf, sec in TF_SECONDS.items()}
            self.default_tf = "M15" if len(self.bars) > 60000 else "M5"
            self.results = {}
            self.status = {v: {"state": "queued"} for v in self.variants}
        self._load_caches()
        with self.lock:
            self.pending = [v for v in self.variants if v not in self.results]
        self.start()
        return self.meta()

    def selection(self, name, frm, to):
        rows = [b for b in self.bars if frm <= b[0] <= to]
        csv = "ts,datetime,open,high,low,close\n" + "\n".join(
            f"{int(b[0])},{time.strftime('%Y-%m-%d %H:%M', time.gmtime(b[0]))},{b[1]},{b[2]},{b[3]},{b[4]}"
            for b in rows)
        payload = self.trades_payload(name)
        trs = [t for t in payload.get("trades", [])
               if t.get("opened_at") is not None and frm <= t["opened_at"] <= to]
        return {"from": frm, "to": to, "bars": len(rows), "trades": trs,
                "net": round(sum(t["net"] or 0 for t in trs), 2),
                "wins": sum(1 for t in trs if (t["net"] or 0) > 0),
                "losses": sum(1 for t in trs if (t["net"] or 0) < 0),
                "csv": csv, "chars": len(csv)}

    # ---- API payloads -----------------------------------------------------
    def meta(self):
        with self.lock:
            status = dict(self.status)
        return {"symbol": self.symbol, "source": self.source, "bars": len(self.bars),
                "range": self.range, "variants": self.variants, "status": status,
                "capital": self.capital, "risk": self.risk, "default_tf": self.default_tf,
                "algo_default": {"children": ALGO_DEFAULT_CHILDREN, "mults": CHILD_MULTS_10,
                                 "bad_hour": True, "chain3_candles": ALGO_DEFAULT_CHAIN3_CANDLES,
                                 "note": "ten children + bad-hour + 3-loss chain, on baseline mothers"},
                "pyramid_accounting": "lab_pyr_true_pnl (volume-weighted legs)",
                "timeframes": list(TF_SECONDS)}

    def trades_payload(self, name):
        with self.lock:
            r = self.results.get(name)
            st = self.status.get(name, {})
        if not r:
            return {"variant": name, "ready": False, "status": st}
        trs = []
        for t in r["trades"]:
            trs.append({"id": t.get("trade_id"), "engine": t.get("engine"), "side": t.get("side"),
                        "entry": t.get("entry"), "exit": t.get("exit"),
                        "opened_at": t.get("opened_at"), "closed_at": t.get("closed_at"),
                        "legs": t.get("legs_count", 1), "volume": t.get("volume"),
                        "net": t.get("net_after_cost_usd"), "r": t.get("r_multiple"),
                        "reason": t.get("exit_reason"), "mfe_r": t.get("mfe_r"), "mae_r": t.get("mae_r"),
                        "risk_usd": t.get("initial_risk_usd"), "stop_dist": t.get("initial_stop_dist_price")})
        return {"variant": name, "ready": True, "status": st, "summary": r["summary"],
                "monthly": monthly_breakdown(r["trades"]), "trades": trs}

    # ---- children algorithm + mother filters -----------------------------
    def _rel_bucket(self, ts, tz_name, open_time):
        tz = ZoneInfo(tz_name)
        local = datetime.fromtimestamp(float(ts), tz=timezone.utc).astimezone(tz)
        open_dt = datetime(local.year, local.month, local.day,
                           open_time.hour, open_time.minute, tzinfo=tz)
        return int(math.floor((float(ts) - open_dt.timestamp()) / 3600.0))

    def _enrich_mothers(self, name):
        with self.lock:
            r = self.results.get(name)
        if not r:
            return None
        moms = []
        for t in r["trades"]:
            e = dict(t)
            e["_open_idx"] = bisect.bisect_left(self.bar_ts, int(t["opened_at"]))
            e["_close_idx"] = bisect.bisect_right(self.bar_ts, int(t["closed_at"])) - 1
            e["_won"] = t["net_after_cost_usd"] > 0
            for sname, tz_name, open_time in SESSION_DEFS:
                e[f"_rel_{sname}"] = self._rel_bucket(t["opened_at"], tz_name, open_time)
            oi = bisect.bisect_left(self.bar_ts, int(t["opened_at"]))
            ci = bisect.bisect_right(self.bar_ts, int(t["closed_at"])) - 1
            stop = t.get("initial_stop_dist_price") or 0
            if ci > oi and stop:
                sgn = 1.0 if t["side"] == "buy" else -1.0
                path = [sgn * (self.bars[j][4] - t["entry"]) / stop for j in range(oi, ci)]
                path.append(t.get("r_multiple") or 0.0)
                vol = t.get("volume") or 0.0
                e["_oi"] = oi
                e["_path"] = path
                e["_vol"] = vol
                e["_conv"] = (t["initial_risk_usd"] / (stop * vol)) if vol else 100.0
            else:
                e["_oi"] = oi
                e["_path"] = None
                e["_vol"] = t.get("volume") or 0.0
                e["_conv"] = 100.0
            moms.append(e)
        moms.sort(key=lambda t: t["opened_at"])
        return moms

    def _child_net_1x(self, m, x):
        j = m["_oi"] + x
        sc = (self.spreads[j] if j < len(self.spreads) else 0.30) * m["_vol"] * m["_conv"]
        return (m["_path"][-1] - m["_path"][x]) * m["initial_risk_usd"] - sc

    def _children_setup(self, moms, child_count, mults):
        tot = {}
        for m in moms:
            if not m["_path"]:
                continue
            last = len(m["_path"]) - 1
            # Ranking domain identical to the reference research scripts
            # (child_ten_children.py / child_ten_filter_stats.py): candle
            # indices 1..min(last, 220); entries still require x < last.
            for x in range(1, min(last, CHILD_MAX_CANDLE) + 1):
                if m["_path"][x] <= 0:
                    continue
                s, n = tot.get(x, (0.0, 0))
                tot[x] = (s + self._child_net_1x(m, x), n + 1)
        ranked = sorted(tot.items(), key=lambda kv: kv[1][0], reverse=True)
        chosen = [(x, s, n) for x, (s, n) in ranked[:child_count]]
        assignment = {x: float(mults[i]) for i, (x, _s, _n) in enumerate(chosen)}
        candles_sorted = sorted(assignment)
        by_candle = {x: (s, n) for x, s, n in chosen}
        arrangement = [{"candle": x, "mult": assignment[x],
                        "n1x": by_candle[x][1], "usd1x": round(by_candle[x][0], 2)}
                       for x in candles_sorted]
        for m in moms:
            kids = []
            usd = gp = gl = 0.0
            if m["_path"]:
                last = len(m["_path"]) - 1
                blocked = False
                for x in candles_sorted:
                    if blocked:
                        continue
                    if x < last and m["_path"][x] > 0:
                        one = assignment[x] * self._child_net_1x(m, x)
                        usd += one
                        if one > 0:
                            gp += one
                        elif one < 0:
                            gl += one
                        kids.append({"candle": x, "mult": assignment[x],
                                     "volume": round(m["_vol"] * assignment[x], 4),
                                     "opened_at": int(self.bars[m["_oi"] + x][0]),
                                     "closed_at": m["closed_at"], "side": m["side"],
                                     "entry": round(float(self.bars[m["_oi"] + x][4]), 2),
                                     "exit": m["exit"], "net": round(one, 2)})
                    else:
                        blocked = True
            m["_children"] = kids
            m["_child_usd"] = round(usd, 2)
            m["_child_gp"] = round(gp, 2)
            m["_child_gl"] = round(gl, 2)
        return arrangement

    def _bad_stats(self, moms):
        out = {}
        for sname, _tz, _ot in SESSION_DEFS:
            stats = {}
            for t in moms:
                d = stats.setdefault(t[f"_rel_{sname}"], {"bucket": t[f"_rel_{sname}"],
                                                          "won_n": 0, "won_usd": 0.0, "lost_n": 0,
                                                          "lost_usd": 0.0, "total_n": 0, "net_usd": 0.0})
                d["total_n"] += 1
                d["net_usd"] += t["net_after_cost_usd"]
                if t["_won"]:
                    d["won_n"] += 1
                    d["won_usd"] += t["net_after_cost_usd"]
                else:
                    d["lost_n"] += 1
                    d["lost_usd"] += t["net_after_cost_usd"]
            rows = []
            for b in sorted(stats):
                d = stats[b]
                for k in ("won_usd", "lost_usd", "net_usd"):
                    d[k] = round(d[k], 2)
                d["bad_default"] = bool(d["net_usd"] < 0 and d["total_n"] >= 5)
                rows.append(d)
            out[sname] = rows
        return out

    @staticmethod
    def _apply_cooldown(trades, trigger_n, cooldown):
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
        return kept, skipped

    def algo_meta(self, name):
        moms = self._enrich_mothers(name)
        if moms is None:
            return {"variant": name, "ready": False}
        arrangement = self._children_setup(moms, 10, CHILD_MULTS_10)
        return {"variant": name, "ready": True, "arrangement": arrangement,
                "bad": self._bad_stats(moms), "default_mults": CHILD_MULTS_10}

    def algo_payload(self, name, p):
        moms = self._enrich_mothers(name)
        if moms is None:
            return {"variant": name, "ready": False}
        child_count = max(2, min(10, int(p.get("children", 10))))
        mults = p.get("mults") or default_mults(child_count)
        mults = (list(mults) + default_mults(child_count))[:child_count]
        arrangement = self._children_setup(moms, child_count, mults)
        bad_stats = self._bad_stats(moms)

        kept = list(moms)
        if p.get("rule2"):
            kept, _sk = self._apply_cooldown(kept, 2, int(p.get("k2", 200)))
        if p.get("rule3"):
            kept, _sk = self._apply_cooldown(kept, 3, int(p.get("k3", 3000)))
        if p.get("bad"):
            bad_l = set(p.get("badLondon") or [])
            bad_n = set(p.get("badNY") or [])
            kept = [t for t in kept if t["_rel_London"] not in bad_l and t["_rel_NewYork"] not in bad_n]

        trs = []
        child_trades = []
        combined_monthly = []
        for i, t in enumerate(kept):
            trs.append({"id": t.get("trade_id"), "engine": t.get("engine"), "side": t.get("side"),
                        "entry": t.get("entry"), "exit": t.get("exit"),
                        "opened_at": t.get("opened_at"), "closed_at": t.get("closed_at"),
                        "legs": t.get("legs_count", 1), "volume": t.get("volume"),
                        "net": t.get("net_after_cost_usd"), "r": t.get("r_multiple"),
                        "reason": t.get("exit_reason"), "mfe_r": t.get("mfe_r"), "mae_r": t.get("mae_r"),
                        "risk_usd": t.get("initial_risk_usd"), "stop_dist": t.get("initial_stop_dist_price"),
                        "child_entries": len(t["_children"]), "child_usd": t["_child_usd"],
                        "children": t["_children"]})
            combined_monthly.append(t)
            for k in t["_children"]:
                kk = dict(k)
                kk["mother_i"] = i
                kk["mother_id"] = t.get("trade_id")
                child_trades.append(kk)
                combined_monthly.append({"closed_at": k["closed_at"], "net_after_cost_usd": k["net"], "legs_count": 1})
        mgp = round(sum(t["net_after_cost_usd"] for t in kept if t["net_after_cost_usd"] > 0), 2)
        mgl = round(sum(t["net_after_cost_usd"] for t in kept if t["net_after_cost_usd"] <= 0), 2)
        cgp = round(sum(t["_child_gp"] for t in kept), 2)
        cgl = round(sum(t["_child_gl"] for t in kept), 2)
        summary = {"kept_mothers": len(kept), "removed_mothers": len(moms) - len(kept),
                   "mother_gross_profit": mgp, "mother_gross_loss": mgl,
                   "mothers_net": round(mgp + mgl, 2), "child_entries": len(child_trades),
                   "child_gross_profit": cgp, "child_gross_loss": cgl,
                   "children_net": round(cgp + cgl, 2),
                   "total_gross_profit": round(mgp + cgp, 2),
                   "total_gross_loss": round(mgl + cgl, 2),
                   "basket": round(mgp + mgl + cgp + cgl, 2)}
        return {"variant": name, "ready": True, "arrangement": arrangement, "bad": bad_stats,
                "summary": summary, "monthly": monthly_breakdown(combined_monthly),
                "trades": trs, "childTrades": child_trades}


HTML = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Champions Replay Studio</title>
<style>
:root{--bg:#0b1220;--panel:#101a2e;--line:rgba(148,163,184,.18);--text:#dbe6fb;--sub:#8ea3c4;--green:#10b981;--red:#f43f5e;--accent:#3b82f6;--mono:ui-monospace,Menlo,Consolas,monospace}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,Segoe UI,Roboto,sans-serif}
header{display:flex;flex-wrap:wrap;gap:10px;align-items:center;padding:12px 16px;border-bottom:1px solid var(--line);background:var(--panel)}
header h1{font-size:16px;margin:0 14px 0 0}
.badge{font-size:12px;color:var(--sub)}
select,button{background:#0b1220;color:var(--text);border:1px solid var(--line);border-radius:8px;padding:6px 10px;font-size:13px;cursor:pointer}
button:hover,select:hover{border-color:var(--accent)}
.cards{display:flex;flex-wrap:wrap;gap:10px;padding:12px 16px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:10px 14px;min-width:110px}
.card .k{font-size:11px;color:var(--sub)}.card .v{font-size:18px;font-weight:600;font-family:var(--mono)}
.pos{color:var(--green)}.neg{color:var(--red)}
#chartWrap{position:relative;margin:0 16px;border:1px solid var(--line);border-radius:10px;background:#0a0f1c;overflow:hidden}
#chart{display:block;width:100%;height:56vh;cursor:crosshair}
#toolbar{position:absolute;top:8px;left:8px;display:flex;gap:6px;z-index:5}
#readout{position:absolute;top:8px;right:8px;font-family:var(--mono);font-size:12px;color:var(--sub);background:rgba(11,18,32,.8);padding:4px 8px;border-radius:6px;z-index:5;pointer-events:none}
#hint{position:absolute;bottom:6px;left:8px;font-size:11px;color:var(--sub);z-index:5;pointer-events:none}
.grid{display:grid;grid-template-columns:1.2fr .8fr;gap:12px;padding:12px 16px}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px}
.panel h2{font-size:13px;margin:0 0 8px;color:var(--sub);font-weight:600}
table{width:100%;border-collapse:collapse;font-family:var(--mono);font-size:12px}
th,td{padding:4px 6px;text-align:right;border-bottom:1px solid var(--line);white-space:nowrap}
th{color:var(--sub);font-weight:500}td:first-child,th:first-child{text-align:left}
#tradeList{max-height:340px;overflow:auto}
tr.trade{cursor:pointer}tr.trade:hover{background:rgba(59,130,246,.12)}tr.trade.sel{background:rgba(59,130,246,.22)}
#report{font-family:var(--mono);font-size:12px;white-space:pre-wrap;max-height:340px;overflow:auto;color:var(--text)}
#selbox{position:absolute;border:1px dashed #3b82f6;background:rgba(59,130,246,.14);pointer-events:none;display:none;z-index:4}
#selwrap{margin:0 16px 16px}
#selpre{margin:0;background:#0a0f1c;border:1px solid var(--line);border-radius:8px;padding:8px;font-size:11px;max-height:240px;overflow:auto;color:var(--sub);font-family:var(--mono)}
#toast{position:fixed;bottom:16px;left:50%;transform:translateX(-50%);background:#16314f;border:1px solid #2a5b91;padding:8px 16px;border-radius:8px;opacity:0;transition:opacity .2s;pointer-events:none;z-index:20;font-size:13px}
#toast.on{opacity:1}
.monthly{margin:0 16px 16px}
#algoPanel{margin:0 16px 12px}
.ctl{display:flex;flex-wrap:wrap;gap:8px 14px;align-items:center}
.ctl label{display:inline-flex;gap:5px;align-items:center;font-size:12px;color:var(--sub)}
.ctl input[type=number]{width:62px;background:#0b1220;color:var(--text);border:1px solid var(--line);border-radius:6px;padding:4px 6px;font-size:12px}
.bucket{display:inline-flex;gap:4px;align-items:center;border:1px solid var(--line);border-radius:999px;padding:2px 7px;margin:2px;font-family:var(--mono);font-size:11px;color:var(--sub)}
.bucket b{color:var(--text)}
@media(max-width:900px){.grid{grid-template-columns:1fr}}
</style></head>
<body>
<header>
  <h1>📈 Champions Replay Studio</h1>
  <span class="badge" id="meta">loading…</span>
  <span style="flex:1"></span>
  <label class="badge">variant <select id="variant"></select></label>
  <label class="badge">📂 data <input type="file" id="fileIn" accept=".csv,.csv.gz,.txt" style="font-size:12px"></label>
  <span class="badge" id="loadMsg"></span>
  <label class="badge">timeframe <select id="tf"></select></label>
  <button id="resetZoom">Reset zoom</button>
</header>
<div class="cards" id="cards"></div>
<div class="panel" id="algoPanel"><h2>الگوریتم فرزندها + فیلترها</h2>
  <div class="ctl">
    <label><input type="checkbox" id="algoOn" checked> فعال‌سازی فرزندها</label>
    <label>تعداد فرزند <input type="number" id="childCount" min="2" max="10" value="10"></label>
    <span id="multBox"></span>
    <label><input type="checkbox" id="badOn" checked> حذف ساعت بد</label>
    <label><input type="checkbox" id="rule2On"> بعد از ۲ ضرر <input type="number" id="k2" value="200" min="0"> کندل صبر</label>
    <label><input type="checkbox" id="rule3On" checked> بعد از ۳ ضرر <input type="number" id="k3" value="3000" min="0"> کندل صبر</label>
    <label><input type="checkbox" id="gridDay"> گرید روزانه</label>
    <label><input type="checkbox" id="gridMonth"> گرید ماهانه</label>
    <button id="applyAlgo">اعمال</button>
    <button id="clearAlgo">حالت عادی</button>
    <span class="badge" id="algoInfo"></span>
  </div>
  <div id="badBuckets" style="margin-top:6px"></div>
  <div id="arrangement" class="badge" style="margin-top:4px"></div>
</div>
<div id="chartWrap">
  <div id="toolbar"><button id="zoomIn">＋</button><button id="zoomOut">－</button></div>
  <canvas id="chart"></canvas>
  <div id="selbox"></div>
  <div id="readout"></div>
  <div id="hint">drag = select region · shift+drag = pan · wheel = zoom · double-click = zoom to selection · click a trade = inspect</div>
</div>
<div class="panel" id="selwrap"><h2>Region selection</h2>
  <div id="selkv" class="badge">Drag a region on the chart — its candles, trades and net will appear here.</div>
  <div style="margin:8px 0"><button id="copycsv">Copy CSV</button> <button id="copyjson">Copy JSON</button> <button id="zoomsel">Zoom to selection</button> <button id="clearsel">Clear</button></div>
  <pre id="selpre">—</pre>
</div>
<div class="grid">
  <div class="panel"><h2>Trades <span id="tradeCount" class="badge"></span></h2><div id="tradeList"></div></div>
  <div class="panel"><h2>Trade report</h2><div id="report">Click a trade (row or chart dot) to see entry → exit, legs, R, MFE/MAE and exit reason.</div></div>
</div>
<div id="toast"></div>
<div class="panel monthly"><h2>Monthly breakdown</h2><div id="monthly"></div></div>
<script>
let META=null, CANDLES=[], TF=null, VARIANT=null, TRADES=[], SUMMARY=null, MONTHLY=[];
let ALGO_SUMMARY=null, CHILDTRADES=[], ALGOMETA=null;
let algoAutoDone=false; // default algorithm auto-applies once per variant/data
let view={start:0,count:220}, hover=null, selected=null, dpr=window.devicePixelRatio||1;
let sel=null, SELCACHE=null, LAST=null;
const PT=10, PB=22;
const cv=document.getElementById('chart'), ctx=cv.getContext('2d');
const $=id=>document.getElementById(id);
function toast(msg){const t=$('toast');t.textContent=msg;t.classList.add('on');setTimeout(()=>t.classList.remove('on'),2200);}
function fmt$(x){if(x==null)return '–';const s=x<0?'−':'+';return s+'$'+Math.abs(x).toFixed(2);}
function cls(x){return x>0?'pos':(x<0?'neg':'');}
function tsStr(ts,full){const d=new Date(ts*1000);const p=n=>String(n).padStart(2,'0');
  return full?d.getUTCFullYear()+'-'+p(d.getUTCMonth()+1)+'-'+p(d.getUTCDate())+' '+p(d.getUTCHours())+':'+p(d.getUTCMinutes())
             :p(d.getUTCMonth()+1)+'-'+p(d.getUTCDate())+' '+p(d.getUTCHours())+':'+p(d.getUTCMinutes());}
async function j(url){const r=await fetch(url);return r.json();}
function lowerBound(arr,ts){let lo=0,hi=arr.length;while(lo<hi){const m=(lo+hi)>>1;if(arr[m][0]<ts)lo=m+1;else hi=m;}return lo;}
function idxForTime(ts){if(!CANDLES.length)return 0;const i=lowerBound(CANDLES,ts);return Math.min(i,CANDLES.length-1);}
function defaultMults(n){return [10,10,9,8,7,6,5,4,3,2].slice(0,n);}
function renderMultInputs(){const n=Math.max(2,Math.min(10,+$('childCount').value||10));$('childCount').value=n;
  const old=[...document.querySelectorAll('.multIn')].map(e=>e.value);
  const defs=defaultMults(n);let h='<span class="badge">حجم فرزندها (ضریب مادر، به‌ترتیب قدرت کندل):</span> ';
  const ranked=(ALGOMETA&&ALGOMETA.ready)?[...ALGOMETA.arrangement].sort((a,b)=>b.usd1x-a.usd1x).slice(0,n):[];
  for(let i=0;i<n;i++){const v=old[i]!==undefined&&old[i]!==''?old[i]:defs[i];
    const candleLab=ranked[i]?` · c${ranked[i].candle}`:'';
    h+=`<label>فرزند${i+1}${candleLab} <input class="multIn" type="number" step="0.5" min="0" value="${v}"></label>`;}
  $('multBox').innerHTML=h;}
function renderBadBuckets(){const el=$('badBuckets');if(!ALGOMETA||!ALGOMETA.ready){el.innerHTML='';$('arrangement').textContent='';return;}
  $('arrangement').textContent='چیدمان: '+ALGOMETA.arrangement.map(a=>`c${a.candle}:${a.mult}x`).join(', ');
  let h='';
  [['London','لندن'],['NewYork','نیویورک']].forEach(([key,label])=>{
    const bad=(ALGOMETA.bad[key]||[]).filter(b=>b.bad_default);
    h+=`<div><span class="badge">ساعت بد ${label}:</span> `+bad.map(b=>
      `<label class="bucket"><input type="checkbox" class="badCk" data-session="${key}" value="${b.bucket}" checked> <b>${b.bucket>=0?'+':''}${b.bucket}</b> n=${b.total_n} net=${fmt$(b.net_usd)}</label>`).join('')+'</div>';});
  el.innerHTML=h;}
async function loadAlgoMeta(){try{const d=await j('/api/algo/meta?variant='+encodeURIComponent(VARIANT));ALGOMETA=d;renderBadBuckets();renderMultInputs();
  if($('algoOn').checked&&!algoAutoDone){algoAutoDone=true;applyAlgo();}}catch(e){}}
async function applyAlgo(){if(!$('algoOn').checked){clearAlgoMode();return;}
  const n=+$('childCount').value||10;
  const mults=[...document.querySelectorAll('.multIn')].map(e=>+e.value||0).join(',');
  const sel=key=>[...document.querySelectorAll(`.badCk[data-session="${key}"]:checked`)].map(e=>e.value).join(',');
  const q=new URLSearchParams({variant:VARIANT,children:n,mults,bad:$('badOn').checked?'1':'0',
    badLondon:sel('London'),badNY:sel('NewYork'),rule2:$('rule2On').checked?'1':'0',k2:$('k2').value||200,
    rule3:$('rule3On').checked?'1':'0',k3:$('k3').value||3000});
  $('algoInfo').textContent='در حال محاسبه…';
  const d=await j('/api/algo/trades?'+q.toString());
  if(!d.ready){$('algoInfo').textContent='بازپخش هنوز آماده نیست';return;}
  ALGO_SUMMARY=d.summary;TRADES=d.trades;CHILDTRADES=d.childTrades;MONTHLY=d.monthly;SUMMARY=null;selected=null;
  $('arrangement').textContent='چیدمان: '+d.arrangement.map(a=>`c${a.candle}:${a.mult}x`).join(', ');
  $('algoInfo').textContent=`مادر مانده ${d.summary.kept_mothers} · ورود فرزند ${d.summary.child_entries} · سبد ${fmt$(d.summary.basket)}`;
  renderCards();renderTrades();renderMonthly();draw();}
function clearAlgoMode(){ALGO_SUMMARY=null;CHILDTRADES=[];selected=null;$('algoInfo').textContent='';loadTrades();}

async function loadMeta(){META=await j('/api/meta');
  $('meta').textContent=`${META.symbol} · ${META.source} · ${META.bars.toLocaleString()} M1 bars${META.bars?' · '+tsStr(META.range[0],true)+' → '+tsStr(META.range[1],true)+' UTC':''}`;
  const vs=$('variant');vs.innerHTML='';META.variants.forEach(v=>{const o=document.createElement('option');o.value=v;o.textContent=v;vs.appendChild(o);});
  VARIANT=META.variants[0];vs.value=VARIANT;
  ALGO_SUMMARY=null;CHILDTRADES=[];ALGOMETA=null;algoAutoDone=false;selected=null;renderMultInputs();
  const ts=$('tf');ts.innerHTML='';META.timeframes.forEach(t=>{const o=document.createElement('option');o.value=t;o.textContent=t;ts.appendChild(o);});
  TF=META.default_tf;ts.value=TF;
  await loadCandles(); await loadTrades(); poll();
}
async function loadCandles(){const d=await j('/api/candles?tf='+TF);CANDLES=d.candles;
  view.count=Math.min(220,CANDLES.length);view.start=Math.max(0,CANDLES.length-view.count);draw();}
async function loadTrades(){const d=await j('/api/trades?variant='+VARIANT);
  if(d.ready){TRADES=d.trades;SUMMARY=d.summary;MONTHLY=d.monthly;}else{TRADES=[];SUMMARY=null;MONTHLY=[];}
  renderCards();renderTrades();renderMonthly();draw();
  if(d.ready&&!ALGOMETA)loadAlgoMeta();}
let pollTimer=null;
async function poll(){const m=await j('/api/meta');META.status=m.status;
  const running=Object.values(m.status).some(s=>s.state==='running'||s.state==='queued');
  const cur=m.status[VARIANT];
  if(cur&&cur.state==='done'&&(!SUMMARY)&&(!ALGO_SUMMARY)){await loadTrades();}
  renderCards();
  if(running){pollTimer=setTimeout(poll,2000);}else if(pollTimer){clearTimeout(pollTimer);pollTimer=null;}}

function renderCards(){const c=$('cards');const st=META.status[VARIANT]||{};
  if(ALGO_SUMMARY){const s=ALGO_SUMMARY;const items=[['basket',fmt$(s.basket),cls(s.basket)],['mothers net',fmt$(s.mothers_net),cls(s.mothers_net)],
    ['mother profit',fmt$(s.mother_gross_profit),'pos'],['mother loss',fmt$(s.mother_gross_loss),'neg'],
    ['children net',fmt$(s.children_net),cls(s.children_net)],['child profit',fmt$(s.child_gross_profit),'pos'],['child loss',fmt$(s.child_gross_loss),'neg'],
    ['total profit',fmt$(s.total_gross_profit),'pos'],['total loss',fmt$(s.total_gross_loss),'neg'],
    ['kept mothers',s.kept_mothers,''],['removed mothers',s.removed_mothers,''],['child entries',s.child_entries,'']];
    c.innerHTML=items.map(([k,v,cl])=>`<div class="card"><div class="k">${k}</div><div class="v ${cl}">${v}</div></div>`).join('');return;}
  if(!SUMMARY){c.innerHTML=`<div class="card"><div class="k">status</div><div class="v" style="font-size:13px">${st.state||'…'}${st.state==='running'?' ⏳':''}</div></div>`;return;}
  const s=SUMMARY;const items=[['net',fmt$(s.net_after_cost_usd),cls(s.net_after_cost_usd)],['PF',s.pf??'–',''],['max DD','$'+(s.max_dd_usd_after??0).toFixed(0),'neg'],
    ['trades',s.trades??0,''],['win %',(s.win_rate_pct??0).toFixed(1),''],['exp R',(s.expectancy_r??0).toFixed(3),cls(s.expectancy_r)]];
  c.innerHTML=items.map(([k,v,cl])=>`<div class="card"><div class="k">${k}</div><div class="v ${cl}">${v}</div></div>`).join('');}

function renderTrades(){const el=$('tradeList');$('tradeCount').textContent=TRADES.length?`(${TRADES.length})`:'';
  if(!TRADES.length){el.innerHTML='<div class="badge">Replay running… trades appear when ready.</div>';return;}
  let h='<table><thead><tr><th>#</th><th>engine</th><th>side</th><th>entry→exit</th><th>legs</th><th>net</th><th>R</th></tr></thead><tbody>';
  TRADES.forEach((t,i)=>{const eng=(t.engine||'').startsWith('M5')?'M5':'H1';
    h+=`<tr class="trade${selected===i?' sel':''}" data-i="${i}"><td>${i+1}</td><td>${eng}</td><td class="${t.side==='buy'?'pos':'neg'}">${t.side}</td><td>${tsStr(t.opened_at)}→${tsStr(t.closed_at)}</td><td>${t.legs>1?'×'+t.legs:'1'}</td><td class="${cls(t.net)}">${fmt$(t.net)}</td><td>${t.r==null?'–':t.r.toFixed(2)}</td></tr>`;});
  h+='</tbody></table>';el.innerHTML=h;
  el.querySelectorAll('tr.trade').forEach(r=>r.addEventListener('click',()=>selectTrade(+r.dataset.i,true)));}

function renderMonthly(){const el=$('monthly');if(!MONTHLY.length){el.innerHTML='';return;}
  let h='<table><thead><tr><th>month</th><th>n</th><th>net</th><th>win %</th><th>pyramided</th></tr></thead><tbody>';
  MONTHLY.forEach(m=>{h+=`<tr><td>${m.month}</td><td>${m.n}</td><td class="${cls(m.net)}">${fmt$(m.net)}</td><td>${m.wr}</td><td>${m.pyr}</td></tr>`;});
  el.innerHTML=h+'</tbody></table>';}

function selectTrade(i,jump){selected=i;const t=TRADES[i];if(!t)return;
  if(jump){const idx=idxForTime(t.opened_at);view.start=Math.max(0,Math.min(idx-Math.floor(view.count/2),CANDLES.length-view.count));}
  const eng=t.engine||'';const legs=t.legs>1?`  (${t.legs} legs, pyramided)`:'';
  $('report').textContent=
`Trade #${i+1}  [${eng}]  ${t.side.toUpperCase()}${legs}
Entry : ${t.entry}   @ ${tsStr(t.opened_at,true)} UTC
Exit  : ${t.exit}   @ ${tsStr(t.closed_at,true)} UTC
Volume: ${t.volume} lot   initial risk $${(t.risk_usd||0).toFixed(2)}   stop dist $${(t.stop_dist||0).toFixed(2)}
Net   : ${fmt$(t.net)}   R = ${t.r==null?'–':t.r.toFixed(3)}
MFE   : ${t.mfe_r==null?'–':t.mfe_r.toFixed(2)+' R'}   MAE: ${t.mae_r==null?'–':t.mae_r.toFixed(2)+' R'}
Exit reason: ${t.reason||'–'}`;
  if(t.child_usd!==undefined){$('report').textContent+=`\nChildren: ${t.child_entries} entries · net ${fmt$(t.child_usd)}`+
    (t.children&&t.children.length?'\n'+t.children.map(k=>`  candle ${k.candle} · ${k.mult}x · ${k.volume} lot · ${tsStr(k.opened_at,true)} · ${fmt$(k.net)}`).join('\n'):'');}
  renderTrades();draw();}

// ---- chart ------------------------------------------------------------
function resize(){const w=cv.clientWidth,h=cv.clientHeight;cv.width=w*dpr;cv.height=h*dpr;ctx.setTransform(dpr,0,0,dpr,0,0);draw();}
function draw(){const W=cv.clientWidth,H=cv.clientHeight;ctx.clearRect(0,0,W,H);
  if(!CANDLES.length)return;
  const padR=64,padB=22,padT=10,padL=8;const plotW=W-padR-padL,plotH=H-padB-padT;
  view.start=Math.max(0,Math.min(view.start,CANDLES.length-1));
  view.count=Math.max(20,Math.min(view.count,CANDLES.length));
  if(view.start+view.count>CANDLES.length)view.start=CANDLES.length-view.count;
  const s=view.start,n=view.count;const vis=CANDLES.slice(s,s+n);
  let lo=Infinity,hi=-Infinity;vis.forEach(c=>{lo=Math.min(lo,c[3]);hi=Math.max(hi,c[2]);});
  // include visible trade prices so markers stay in view
  TRADES.forEach(t=>{const ei=idxForTime(t.opened_at),xi=idxForTime(t.closed_at);
    if((ei>=s-2&&ei<=s+n+2)||(xi>=s-2&&xi<=s+n+2)){lo=Math.min(lo,t.entry,t.exit);hi=Math.max(hi,t.entry,t.exit);}});
  const pad=(hi-lo)*0.08||1;lo-=pad;hi+=pad;
  const x=i=>padL+(i-s+0.5)*plotW/n;const y=p=>padT+(hi-p)*plotH/(hi-lo);
  // grid + price axis
  ctx.font='11px '+getComputedStyle(document.body).fontFamily;ctx.fillStyle='#8ea3c4';ctx.strokeStyle='rgba(148,163,184,.12)';ctx.lineWidth=1;
  for(let g=0;g<=5;g++){const p=lo+(hi-lo)*g/5;const yy=y(p);ctx.beginPath();ctx.moveTo(padL,yy);ctx.lineTo(W-padR,yy);ctx.stroke();ctx.fillText(p.toFixed(2),W-padR+6,yy+4);}
  // time axis
  const step=Math.max(1,Math.floor(n/6));
  for(let i=s;i<s+n;i+=step){const xx=x(i);ctx.fillText(tsStr(CANDLES[i][0]),xx-30,H-6);}
  // optional vertical UTC day/month grid
  const showDay=$('gridDay')&&$('gridDay').checked, showMonth=$('gridMonth')&&$('gridMonth').checked;
  if(showDay||showMonth){let prevDay='',prevMonth='';
    if(s>0){const pd=new Date(CANDLES[s-1][0]*1000);prevDay=pd.getUTCFullYear()+'-'+pd.getUTCMonth()+'-'+pd.getUTCDate();prevMonth=pd.getUTCFullYear()+'-'+pd.getUTCMonth();}
    for(let i=s;i<s+n;i++){const d=new Date(CANDLES[i][0]*1000);
      const dayKey=d.getUTCFullYear()+'-'+d.getUTCMonth()+'-'+d.getUTCDate();
      const monthKey=d.getUTCFullYear()+'-'+d.getUTCMonth();
      const isDay=dayKey!==prevDay,isMonth=monthKey!==prevMonth;
      if((showMonth&&isMonth)||(showDay&&isDay)){const xx=x(i);ctx.save();
        ctx.strokeStyle=(showMonth&&isMonth)?'rgba(251,191,36,.55)':'rgba(148,163,184,.30)';
        ctx.lineWidth=(showMonth&&isMonth)?1.4:1;ctx.beginPath();ctx.moveTo(xx,padT);ctx.lineTo(xx,H-padB);ctx.stroke();
        ctx.fillStyle=(showMonth&&isMonth)?'#fbbf24':'#8ea3c4';ctx.font='10px monospace';
        const lab=(showMonth&&isMonth)?d.toLocaleDateString('en-GB',{month:'short',year:'2-digit',timeZone:'UTC'}):String(d.getUTCDate()).padStart(2,'0');
        ctx.fillText(lab,xx+3,padT+12);ctx.restore();}
      prevDay=dayKey;prevMonth=monthKey;}}
  // candles
  const cw=Math.max(1,plotW/n*0.7);
  for(let i=s;i<s+n;i++){const c=CANDLES[i];const up=c[4]>=c[1];const col=up?'#10b981':'#f43f5e';
    const xx=x(i);ctx.strokeStyle=col;ctx.beginPath();ctx.moveTo(xx,y(c[2]));ctx.lineTo(xx,y(c[3]));ctx.stroke();
    ctx.fillStyle=col;const yo=y(c[1]),yc=y(c[4]);const top=Math.min(yo,yc),hgt=Math.max(1,Math.abs(yc-yo));
    ctx.fillRect(xx-cw/2,top,cw,hgt);}
  // trade markers
  TRADES.forEach((t,i)=>{const ei=idxForTime(t.opened_at),xi=idxForTime(t.closed_at);
    if(ei<s-2&&xi<s-2)return;if(ei>s+n+2&&xi>s+n+2)return;
    const ex=x(ei),ey=y(t.entry),xx=x(xi),xy=y(t.exit);const col=t.side==='buy'?'#10b981':'#f43f5e';
    ctx.save();ctx.strokeStyle=col;ctx.setLineDash([4,3]);ctx.lineWidth=selected===i?2:1.2;
    ctx.beginPath();ctx.moveTo(ex,ey);ctx.lineTo(xx,xy);ctx.stroke();ctx.setLineDash([]);
    ctx.fillStyle=col;ctx.beginPath();ctx.arc(ex,ey,selected===i?5:3.5,0,7);ctx.fill();
    ctx.beginPath();ctx.arc(xx,xy,selected===i?5:3.5,0,7);ctx.strokeStyle=col;ctx.lineWidth=1.5;ctx.stroke();
    if(t.legs>1){ctx.fillStyle='#fbbf24';ctx.font='10px monospace';ctx.fillText('×'+t.legs,ex+6,ey-6);}
    const mx=(ex+xx)/2,my=(ey+xy)/2;ctx.font='11px monospace';ctx.fillStyle=t.net>=0?'#10b981':'#f43f5e';
    ctx.fillText(fmt$(t.net),mx-20,my-6);ctx.restore();});
  // child entry markers (amber), all exiting at the mother's exit
  if(CHILDTRADES.length){CHILDTRADES.forEach(k=>{const ci=idxForTime(k.opened_at),xi=idxForTime(k.closed_at);
    if(ci<s-2&&xi<s-2)return;if(ci>s+n+2&&xi>s+n+2)return;
    const cx=x(ci),cy=y(k.entry),xx=x(xi),xy=y(k.exit);const isSel=selected===k.mother_i;
    ctx.save();ctx.strokeStyle=isSel?'rgba(251,191,36,.85)':'rgba(251,191,36,.38)';ctx.setLineDash([2,3]);ctx.lineWidth=isSel?1.4:1;
    ctx.beginPath();ctx.moveTo(cx,cy);ctx.lineTo(xx,xy);ctx.stroke();ctx.setLineDash([]);
    ctx.fillStyle='#fbbf24';ctx.beginPath();ctx.arc(cx,cy,isSel?4.5:2.6,0,7);ctx.fill();
    if(isSel){ctx.font='10px monospace';ctx.fillText(`C${k.candle} · ${k.mult}x`,cx+5,cy-5);}
    ctx.restore();});}
  // crosshair
  if(hover){const {mx,my}=hover;ctx.strokeStyle='rgba(219,230,251,.3)';ctx.setLineDash([3,3]);
    ctx.beginPath();ctx.moveTo(mx,padT);ctx.lineTo(mx,H-padB);ctx.moveTo(padL,my);ctx.lineTo(W-padR,my);ctx.stroke();ctx.setLineDash([]);
    const i=Math.round(s+(mx-padL)/plotW*n-0.5);if(i>=s&&i<s+n){const c=CANDLES[i];
      $('readout').textContent=`${tsStr(c[0],true)}  O${c[1]} H${c[2]} L${c[3]} C${c[4]}`;}}
}
// ---- region selection (drag with the mouse) ------------------------------
function drawSelBox(){const box=$('selbox');if(!sel){box.style.display='none';return;}
  const x1=Math.min(sel.x1,sel.x2),x2=Math.max(sel.x1,sel.x2);
  box.style.display='block';box.style.left=x1+'px';box.style.top=PT+'px';
  box.style.width=Math.max(1,x2-x1)+'px';box.style.height=(cv.clientHeight-PT-PB)+'px';}
function pxToIndex(px){const W=cv.clientWidth,padL=8,padR=64,n=view.count;
  const plotW=W-padL-padR;const s=view.start;
  return Math.max(0,Math.min(CANDLES.length-1, s+Math.floor((px-padL)/plotW*n)));}
async function selectRange(i1,i2){
  const a=Math.min(i1,i2),b=Math.max(i1,i2);
  const frm=CANDLES[a][0],to=CANDLES[b][0]; LAST={start:a,to:b};
  $('selkv').textContent='reading…';
  try{
    const d=await j('/api/selection?variant='+encodeURIComponent(VARIANT)+'&from='+Math.floor(frm)+'&to='+Math.ceil(to));
    SELCACHE=d;
    $('selkv').innerHTML=`${tsStr(d.from,true)} → ${tsStr(d.to,true)} UTC<br>`+
      `candles <b>${d.bars}</b> · trades <b>${d.trades.length}</b> (W ${d.wins} / L ${d.losses}) · net <b class="${cls(d.net)}">${fmt$(d.net)}</b>`;
    $('selpre').textContent=d.csv.slice(0,3000)+(d.chars>3000?'\n…':'');
    try{await navigator.clipboard.writeText(d.csv);toast(`${d.bars} candles copied`);}
    catch(_){toast(`${d.bars} candles ready (Copy CSV button)`);}
  }catch(err){$('selkv').textContent='error: '+err.message;}
}
function zoomToSel(){if(!LAST){toast('Drag a region first');return;}
  view.start=LAST.start;view.count=Math.max(20,LAST.to-LAST.start+1);
  sel=null;drawSelBox();draw();toast('Zoomed to selection');}
function clearSel(){sel=null;SELCACHE=null;LAST=null;drawSelBox();
  $('selkv').textContent='Drag a region on the chart — its candles, trades and net will appear here.';$('selpre').textContent='—';}

// ---- interaction ------------------------------------------------------
let dragging=false,dragX=0,dragStart=0,dragMode='sel';
cv.addEventListener('mousedown',e=>{dragging=true;dragX=e.clientX;dragStart=view.start;
  const r=cv.getBoundingClientRect();const mx=e.clientX-r.left;
  if(e.shiftKey){dragMode='pan';}else{dragMode='sel';sel={x1:mx,x2:mx};drawSelBox();}});
window.addEventListener('mouseup',e=>{if(!dragging)return;dragging=false;
  if(dragMode==='sel'&&sel){const r=cv.getBoundingClientRect();const mx=e.clientX-r.left;
    sel.x2=mx;drawSelBox();
    if(Math.abs(sel.x2-sel.x1)>8){selectRange(pxToIndex(sel.x1),pxToIndex(sel.x2));}
    else{sel=null;drawSelBox();}}});
cv.addEventListener('mousemove',e=>{const r=cv.getBoundingClientRect();const mx=e.clientX-r.left,my=e.clientY-r.top;
  if(dragging){
    if(dragMode==='pan'){const plotW=cv.clientWidth-72;const per=plotW/view.count;view.start=dragStart-Math.round((e.clientX-dragX)/per);draw();}
    else if(sel){sel.x2=mx;drawSelBox();}
    return;}
  hover={mx,my};draw();});
cv.addEventListener('mouseleave',()=>{hover=null;$('readout').textContent='';draw();});
cv.addEventListener('wheel',e=>{e.preventDefault();const r=cv.getBoundingClientRect();const mx=e.clientX-r.left;
  const plotW=cv.clientWidth-72;const frac=(mx-8)/plotW;const anchor=view.start+frac*view.count;
  const f=e.deltaY>0?1.2:1/1.2;view.count=Math.round(view.count*f);view.start=Math.round(anchor-frac*view.count);draw();},{passive:false});
cv.addEventListener('dblclick',()=>{if(LAST)zoomToSel();});
cv.addEventListener('click',e=>{if(Math.abs(e.clientX-dragX)>4)return;const r=cv.getBoundingClientRect();const mx=e.clientX-r.left,my=e.clientY-r.top;
  const W=cv.clientWidth,padL=8,padR=64,plotW=W-padL-padR;const s=view.start,n=view.count;
  const x=i=>padL+(i-s+0.5)*plotW/n;
  // price scale recompute (match draw)
  const vis=CANDLES.slice(s,s+n);let lo=Infinity,hi=-Infinity;vis.forEach(c=>{lo=Math.min(lo,c[3]);hi=Math.max(hi,c[2]);});
  TRADES.forEach(t=>{const ei=idxForTime(t.opened_at),xi=idxForTime(t.closed_at);if((ei>=s-2&&ei<=s+n+2)||(xi>=s-2&&xi<=s+n+2)){lo=Math.min(lo,t.entry,t.exit);hi=Math.max(hi,t.entry,t.exit);}});
  const pad=(hi-lo)*0.08||1;lo-=pad;hi+=pad;const H=cv.clientHeight,padT=10,padB=22,plotH=H-padT-padB;const y=p=>padT+(hi-p)*plotH/(hi-lo);
  let best=-1,bd=14;TRADES.forEach((t,i)=>{const ei=idxForTime(t.opened_at),xi=idxForTime(t.closed_at);
    [[x(ei),y(t.entry)],[x(xi),y(t.exit)]].forEach(([px,py])=>{const d=Math.hypot(px-mx,py-my);if(d<bd){bd=d;best=i;}});});
  if(best>=0)selectTrade(best,false);});
$('variant').addEventListener('change',async e=>{VARIANT=e.target.value;selected=null;SUMMARY=null;ALGO_SUMMARY=null;CHILDTRADES=[];ALGOMETA=null;algoAutoDone=false;$('algoInfo').textContent='';renderMultInputs();clearSel();await loadTrades();poll();});
$('tf').addEventListener('change',async e=>{TF=e.target.value;clearSel();await loadCandles();});
$('copycsv').addEventListener('click',()=>{if(!SELCACHE)return toast('Drag a region first');
  navigator.clipboard.writeText(SELCACHE.csv).then(()=>toast('CSV copied')).catch(()=>toast('copy failed'));});
$('copyjson').addEventListener('click',()=>{if(!SELCACHE)return toast('Drag a region first');
  const d=SELCACHE;const payload={from:d.from,to:d.to,bars:d.bars,trades:d.trades,net:d.net,wins:d.wins,losses:d.losses};
  navigator.clipboard.writeText(JSON.stringify(payload,null,1)).then(()=>toast('JSON copied')).catch(()=>toast('copy failed'));});
$('zoomsel').addEventListener('click',zoomToSel);
$('clearsel').addEventListener('click',clearSel);
$('fileIn').addEventListener('change',async e=>{const f=e.target.files&&e.target.files[0];if(!f)return;
  $('loadMsg').textContent='copying '+f.name+' into the app…';
  try{const r=await fetch('/api/load?name='+encodeURIComponent(f.name),{method:'POST',body:f});
    const d=await r.json();if(!r.ok||d.error)throw new Error(d.error||('HTTP '+r.status));
    $('loadMsg').textContent='✓ copied: '+f.name+' — replay running';
    selected=null;SUMMARY=null;clearSel();await loadMeta();
  }catch(err){$('loadMsg').textContent='✗ '+err.message;}});
$('resetZoom').addEventListener('click',()=>{view.count=Math.min(220,CANDLES.length);view.start=CANDLES.length-view.count;draw();});
$('zoomIn').addEventListener('click',()=>{view.count=Math.round(view.count/1.3);draw();});
$('zoomOut').addEventListener('click',()=>{view.count=Math.round(view.count*1.3);draw();});
$('childCount').addEventListener('change',renderMultInputs);
$('applyAlgo').addEventListener('click',applyAlgo);
$('clearAlgo').addEventListener('click',()=>{$('algoOn').checked=false;clearAlgoMode();});
$('algoOn').addEventListener('change',e=>{if(!e.target.checked)clearAlgoMode();});
$('gridDay').addEventListener('change',draw);
$('gridMonth').addEventListener('change',draw);
window.addEventListener('resize',resize);
renderMultInputs();
loadMeta().then(resize);
</script>

<div class="panel" id="livePanel"><h2>🔴 ترید لایو (دمو)</h2>
  <div>
    <label><input type="checkbox" id="liveDry"> اجرای آزمایشی (بدون سفارش)</label>
    <button id="liveStart">شروع ترید</button>
    <button id="liveStop">توقف</button>
    <button id="liveFlatten">توقف + بستن همه</button>
    <span class="badge" id="livePhase"></span>
  </div>
  <div id="liveInfo" style="white-space:pre-wrap;margin:6px 0"></div>
  <div id="liveMothers" style="white-space:pre-wrap"></div>
  <pre id="liveLog" style="max-height:240px;overflow:auto"></pre>
</div>
<script>
async function livePost(path, body){try{return await (await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body||{})})).json()}catch(e){return {ok:false,error:String(e)}}}
document.getElementById('liveStart').onclick=async()=>{const r=await livePost('/api/live/start',{dry_run:document.getElementById('liveDry').checked}); if(!r.ok) alert(r.error||'start failed'); pollLive();};
document.getElementById('liveStop').onclick=async()=>{await livePost('/api/live/stop',{flatten:false}); pollLive();};
document.getElementById('liveFlatten').onclick=async()=>{if(confirm('همه پوزیشن‌های تریدر بسته شود؟')){await livePost('/api/live/stop',{flatten:true}); pollLive();}};
async function pollLive(){try{const d=await (await fetch('/api/live/status')).json();
  document.getElementById('livePhase').textContent=(d.running?('در حال اجرا · '+d.phase):'متوقف')+(d.error?(' · خطا: '+d.error):'');
  const ea=d.ea||{}; const ac=d.account||{};
  document.getElementById('liveInfo').textContent='EA: '+(ea.ea_connected?'وصل':'قطع')+' | حساب: '+(ac.login?((ac.login)+' · '+(ac.trade_mode)+' · بالانس '+(ac.balance)):'—')+' | اسپرد: '+((d.ask&&d.bid)?(d.ask-d.bid).toFixed(2):'—')+' | زنجیره ضرر: '+(d.loss_streak!=null?d.loss_streak:'—')+' | آمار: '+JSON.stringify(d.stats||{});
  document.getElementById('liveMothers').textContent=(d.mothers||[]).map(m=>m.engine+' '+m.side+' @'+m.entry+' ticket='+(m.ticket||'—')+' فرزند:'+m.children+(m.traded?'':' (سایه)')).join('\n');
  const lg=document.getElementById('liveLog'); lg.textContent=(d.log||[]).join('\n'); lg.scrollTop=lg.scrollHeight;
}catch(e){}}
setInterval(pollLive,2000); pollLive();
</script>
</body></html>"""



class LiveController:
    """Live demo trading on THIS studio: the researched algorithm
    (baseline mothers + ten sequential children + bad-hour removal +
    3-loss chain) executed on the demo account via the TradeMCPFile
    bridge. The layout (child candles + bad buckets) is taken from the
    studio's own computed arrangement on the loaded data — exactly the
    numbers the algo panel shows. Demo-only guard lives in the trader.
    """

    def __init__(self, studio, a):
        self.studio = studio
        self.a = a
        self.trader = None
        self.thread = None
        self.error = None
        self._mt5 = None

    def _files_dir(self):
        return self.a.live_files_dir or os.environ.get("TRADE_MCP_FILES_DIR", "")

    def _client(self):
        if self._mt5 is None:
            fd = self._files_dir()
            if not fd:
                return None
            self._mt5 = lt.FileMT5(fd)
        return self._mt5

    def layout(self):
        meta = self.studio.algo_meta("baseline")
        if not meta.get("ready"):
            return None
        candles = {str(r["candle"]): float(r["mult"]) for r in meta["arrangement"]}
        bad = {sname: [r["bucket"] for r in rows if r.get("bad_default")]
               for sname, rows in meta["bad"].items()}
        return {"version": 1, "symbol": self.a.live_symbol, "candles": candles,
                "bad_buckets": bad, "min_r": 0.0,
                "source": "studio arrangement on loaded data"}

    def start(self, dry_run):
        if self.thread and self.thread.is_alive():
            return {"ok": False, "error": "already running"}
        fd = self._files_dir()
        if not fd:
            return {"ok": False, "error": "live files dir not set (--live-files-dir)"}
        lay = self.layout()
        if lay is None:
            return {"ok": False, "error": "baseline replay not ready yet"}
        state_dir = Path(self.a.live_state_dir).expanduser()
        state_dir.mkdir(parents=True, exist_ok=True)
        layout_path = state_dir / "layout.json"
        layout_path.write_text(json.dumps(lay, ensure_ascii=False, indent=1),
                               encoding="utf-8")
        targs = argparse.Namespace(
            symbol=self.a.live_symbol, state_dir=str(state_dir),
            layout_file=str(layout_path), refresh_layout=False,
            history_csv="", risk=self.studio.risk,
            capital=float(self.a.live_capital or 0.0),
            commission=self.studio.commission,
            min_h1_atr=self.studio.min_h1_atr, warmup_bars=5000, poll=1.0,
            magic_mother=770101, magic_child=770102, max_spread=0.0,
            dry_run=bool(dry_run), layout_only=False, files_dir=fd,
            ea_wait=float(self.a.live_ea_wait), max_loops=0)
        self.error = None
        self.trader = lt.LiveTrader(lt.FileMT5(fd), targs)
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        return {"ok": True}

    def _run(self):
        try:
            self.trader.run()
        except SystemExit as e:
            self.error = str(e)
        except Exception as e:  # noqa: BLE001
            self.error = f"{type(e).__name__}: {e}"

    def stop(self, flatten):
        if self.trader is None:
            return {"ok": False, "error": "not running"}
        self.trader.stop_requested = True
        if flatten:
            try:
                self.trader.flatten_own("studio stop+flatten")
            except Exception as e:  # noqa: BLE001
                return {"ok": True, "warning": str(e)}
        return {"ok": True}

    def status(self):
        out = {"running": bool(self.thread and self.thread.is_alive()),
               "error": self.error, "symbol": self.a.live_symbol,
               "files_dir": self._files_dir()}
        c = self._client()
        if c is not None:
            try:
                out["ea"] = c.status()
            except Exception as e:  # noqa: BLE001
                out["ea"] = {"ea_connected": False, "reason": str(e)}
        t = self.trader
        if t is None:
            out["phase"] = "idle"
            return out
        out["account"] = t.last_account
        out["phase"] = ("layout" if t.layout is None else
                        "warmup" if t.warmup else "live")
        if not out["running"] and not self.error:
            out["phase"] = "stopped"
        out["bid"], out["ask"] = t.last_bid, t.last_ask
        out["stats"] = t.state.get("stats", {})
        out["loss_streak"] = t.state.get("loss_streak", 0)
        out["triggers"] = len(t.state.get("triggers", []))
        out["layout"] = t.layout
        out["mothers"] = [
            {"engine": m["engine"], "side": m["side"], "entry": m["entry"],
             "ticket": m.get("ticket"), "traded": m.get("traded"),
             "blocked": m.get("blocked"),
             "children": len(m.get("children", {}))}
            for m in t.mothers.values()]
        out["log"] = list(t._log_lines)[-80:]
        return out


def make_handler(studio):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):  # quiet
            pass

        def _send(self, code, body, ctype):
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if u.path == "/":
                self._send(200, HTML, "text/html; charset=utf-8")
            elif u.path == "/api/meta":
                self._send(200, json.dumps(studio.meta()), "application/json")
            elif u.path == "/api/candles":
                tf = (q.get("tf") or [studio.default_tf])[0]
                tf = tf if tf in TF_SECONDS else studio.default_tf
                self._send(200, json.dumps({"tf": tf, "candles": studio.candles[tf]}), "application/json")
            elif u.path == "/api/selection":
                name = (q.get("variant") or [studio.variants[0]])[0]
                try:
                    frm = int(float((q.get("from") or ["0"])[0])); to = int(float((q.get("to") or ["0"])[0]))
                except ValueError:
                    frm, to = 0, 0
                self._send(200, json.dumps(studio.selection(name, frm, to)), "application/json")
            elif u.path == "/api/trades":
                name = (q.get("variant") or [studio.variants[0]])[0]
                self._send(200, json.dumps(studio.trades_payload(name)), "application/json")
            elif u.path == "/api/live/status":
                self._send(200, json.dumps(studio.live.status()), "application/json")
            elif u.path == "/api/algo/meta":
                name = (q.get("variant") or [studio.variants[0]])[0]
                self._send(200, json.dumps(studio.algo_meta(name)), "application/json")
            elif u.path == "/api/algo/trades":
                name = (q.get("variant") or [studio.variants[0]])[0]
                def _il(key):
                    raw = (q.get(key) or [""])[0]
                    return [int(x) for x in raw.split(",") if x.strip() != ""]
                def _fl(key):
                    raw = (q.get(key) or [""])[0]
                    return [float(x) for x in raw.split(",") if x.strip() != ""]
                p = {"children": int((q.get("children") or ["10"])[0]),
                     "mults": _fl("mults"),
                     "bad": (q.get("bad") or ["0"])[0] == "1",
                     "badLondon": _il("badLondon"), "badNY": _il("badNY"),
                     "rule2": (q.get("rule2") or ["0"])[0] == "1",
                     "k2": int((q.get("k2") or ["200"])[0]),
                     "rule3": (q.get("rule3") or ["0"])[0] == "1",
                     "k3": int((q.get("k3") or ["3000"])[0])}
                self._send(200, json.dumps(studio.algo_payload(name, p)), "application/json")
            else:
                self._send(404, "not found", "text/plain")

        def do_POST(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if u.path in ("/api/live/start", "/api/live/stop"):
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    n = 0
                body = {}
                if n > 0:
                    try:
                        body = json.loads(self.rfile.read(n) or b"{}")
                    except Exception:
                        body = {}
                if u.path == "/api/live/start":
                    r = studio.live.start(bool(body.get("dry_run")))
                else:
                    r = studio.live.stop(bool(body.get("flatten")))
                self._send(200, json.dumps(r), "application/json")
                return
            if u.path == "/api/load":
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    n = 0
                if n <= 0:
                    return self._send(400, json.dumps({"error": "empty file"}), "application/json")
                if n > 600 * 1024 * 1024:
                    return self._send(413, json.dumps({"error": "file larger than 600 MB"}), "application/json")
                raw = self.rfile.read(n)
                name = (q.get("name") or ["xauusd_m1_year.csv"])[0]
                name = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(name).name) or "uploaded.csv"
                if raw[:2] == b"\x1f\x8b" and not name.lower().endswith(".gz"):
                    name += ".gz"
                try:
                    DATA_DIR.mkdir(parents=True, exist_ok=True)
                    dest = DATA_DIR / name
                    dest.write_bytes(raw)
                    meta = studio.switch_data(dest, f"copied in: {name}")
                    self._send(200, json.dumps({"ok": True, "meta": meta}), "application/json")
                except Exception as e:  # noqa: BLE001
                    self._send(400, json.dumps({"error": str(e)}), "application/json")
                return
            self._send(404, "not found", "text/plain")
    return H


def main():
    ap = argparse.ArgumentParser(description="Offline Champions Replay Studio (read-only, ORDERS=0)")
    ap.add_argument("--mt5-csv", help="MT5 M1 export CSV (a year of gold)")
    ap.add_argument("--logs-dir", help="folder with recorded s1_ticks_<SYMBOL>_*.jsonl")
    ap.add_argument("--symbol", default="XAUUSD_i")
    ap.add_argument("--variants", nargs="*", default=["baseline", "pyramid_1r"])
    ap.add_argument("--capital", type=float, default=1000.0)
    ap.add_argument("--risk-pct", type=float, default=1.5)
    ap.add_argument("--commission", type=float, default=7.0)
    ap.add_argument("--min-h1-atr", type=float, default=None)
    ap.add_argument("--spec", default=None)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8796)
    ap.add_argument("--live-files-dir", default="",
                    help="MQL5/Files dir for live demo trading (TradeMCPFile EA)")
    ap.add_argument("--live-symbol", default="XAUUSD_i")
    ap.add_argument("--live-state-dir", default=str(ROOT / "live_state"))
    ap.add_argument("--live-capital", type=float, default=0.0,
                    help="engine capital for live sizing; 0 = account balance")
    ap.add_argument("--live-ea-wait", type=float, default=180.0)
    a = ap.parse_args()
    for v in a.variants:
        if v not in cor.VARIANTS and v != "baseline":
            raise SystemExit(f"unknown variant {v!r}; have {list(cor.VARIANTS)}")
    studio = Studio(a)
    studio.start()
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(studio))
    print(f"\n  Champions Replay Studio — {studio.symbol} · {studio.source}")
    print(f"  {len(studio.bars):,} M1 bars · variants {studio.variants}")
    print(f"  Open:  http://127.0.0.1:{a.port}   (live DEMO trading panel inside; demo-only guard)")
    print(f"  Chart shows now; trades stream in as the replay finishes (cached after).\n", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped.")


if __name__ == "__main__":
    main()
