#!/usr/bin/env python3
"""Stream completed native-shadow sessions. Paired responses to a blocked opposite intent.

One first red opportunity per unchanged simple parent, one minimum lot, common action and
native terminal quote. Never sum repeated what-ifs on the same parent. Not a portfolio replay.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import os
import sys
import zlib
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from trade_mcp.native_observation import SCHEMA, T2_END, T2_START, identity, permitted  # noqa: E402

ARMS = ("hold", "reduce", "hedge")
MUTEX = {"own_open", "sibling_open", "sibling_cooldown", "vsnap_coordination"}
GAP = 30
MAX_DELAY = 5


def utc_day(t):
    return datetime.fromtimestamp(t, timezone.utc).date().isoformat()


def num(x):
    return type(x) in (float, int) and math.isfinite(x)


def dollar(move, frame):
    return move * frame["units"][0 if move >= 0 else 1]


def has_units(f):
    u = f["units"]
    return isinstance(u, list) and len(u) == 2 and all(num(x) and x > 0 for x in u)


def spread(f):
    return f["ask"] - f["bid"]


def mark(side, f):
    return f["bid" if side == 1 else "ask"]


def legal(v, minimum, step):
    return v + 1e-9 >= minimum and abs(v / step - round(v / step)) <= 1e-6


def action_size(vol, econ):
    lot, step = econ["min"], econ["step"]
    if not all(num(x) and x > 0 for x in (lot, step, vol)):
        return None
    rem = vol - lot
    if not (
        legal(vol, lot, step)
        and legal(lot, lot, step)
        and (abs(rem) < 1e-9 or legal(rem, lot, step))
    ):
        return None
    return lot


def blocked_frame(f):
    g = f["guards"]
    return bool(g["frozen"] or f["ts"] < max(g["reopen_until"], g["teleport_until"]))


def actionable(f):
    return (
        not blocked_frame(f)
        and has_units(f)
        and spread(f) > 0
        and 0 <= f["quote_age"] <= GAP
        and 0 <= f["ts"] - f["m1_asof"] <= 120
        and num(f["last_m1_close"])
        and 0 <= f["ts"] - f["last_m1_close"] <= 180
        and f["m1_seeded"] > 0
    )


@dataclass
class Parent:
    p: dict
    first: dict
    side: int
    qty: float | None
    bad: set = field(default_factory=set)
    choice: dict | None = None
    action: dict | None = None
    peak: list = field(default_factory=lambda: [0.0, 0.0, 0.0])
    dd: list = field(default_factory=lambda: [0.0, 0.0, 0.0])

    def gain(self, f):
        return dollar(self.side * (mark(self.side, f) - mark(-self.side, self.first)), f)

    def nets(self, f, fee, slip=0):
        """Fee is USD/lot round trip. Slip is additional adverse spread fractions PER execution."""
        v, q, s, a = self.p["vol"], self.qty, self.side, self.action

        def friction(x):
            return slip * spread(x) * x["units"][1]

        hold_unit = self.gain(f) - fee - friction(self.first) - friction(f)
        hold = v * hold_unit
        if a is None:
            return [hold] * 3
        reduced_unit = self.gain(a) - fee - friction(self.first) - friction(a)
        # A SELL hedge enters at bid, buys back at ask (BUY hedge vice versa).
        child_unit = dollar(-s * (mark(-s, f) - mark(s, a)), f) - fee - friction(a) - friction(f)
        return [hold, (v - q) * hold_unit + q * reduced_unit, hold + q * child_unit]

    def mark_dd(self, f, fee):
        for i, value in enumerate(self.nets(f, fee)):
            self.peak[i] = max(self.peak[i], value)
            self.dd[i] = max(self.dd[i], self.peak[i] - value)


class SymbolStudy:
    def __init__(
        self, config, session, fee, stress, signal_side="opposite", *, chart_only_day=None
    ):
        # Explicit offline file-day only. A completed capture always uses verified receipt clocks.
        self.chart_only_day = chart_only_day
        self.signal_side = signal_side
        self.cfg, self.session, self.fee, self.stress = config, session, fee, stress
        self.c = Counter()
        self.parents = {}
        self.pairs = []
        self.prev = None

    def elapsed_clock(self, f):
        return f["ts"] if self.chart_only_day is not None else f["utc"]

    def valid_receipt(self, f):
        if self.chart_only_day is not None:
            # The tape adapter restricts FILE dates before replay. Chart labels are not UTC.
            return f["utc"] is None
        return num(f["utc"]) and permitted(f["utc"])

    def decisions(self, f, post):
        c = self.c
        for i, d in enumerate(f["decisions"]):
            status, reasons, ps = d["status"], d["reasons"], d["parents"]
            if d["index"] != i or d["side"] not in ("buy", "sell"):
                raise ValueError("invalid decision identity/side")
            c["decision:" + status] += 1
            for r in reasons:
                c["reason:" + r] += 1
            c["admitted_with_parent"] += status == "admitted" and bool(ps)
            if len(ps) == 1 and has_units(f):
                w = self.parents.get(ps[0]["id"])
                if w is not None and not w.bad:
                    g = w.gain(f) - self.fee
                    color = "red" if g < 0 else "green" if g > 0 else "flat"
                    align = "same" if d["side"] == w.p["side"] else "opposite"
                    c[f"{status}:{color}:{align}"] += 1
            if status != "occupancy":
                continue  # native fills and merely queued or otherwise vetoed intents are not treatments
            if not reasons or not set(reasons) <= MUTEX:
                raise ValueError("invalid occupancy attribution")
            c["source:" + d["source"]] += 1
            if len(ps) != 1:
                c["offer:ambiguous_holder"] += 1
                continue
            parent = ps[0]
            key = parent["id"]
            w = self.parents.get(key)
            if key not in f["before"] or key not in post or len(post) != 1 or w is None:
                c["offer:not_interior_or_nested"] += 1
                continue
            opposite = parent["side"] != d["side"]
            if not opposite:
                c["offer:same_side"] += 1
                if self.signal_side == "opposite":
                    continue
            if w.bad or not actionable(f) or parent["vol"] != w.p["vol"] or w.qty is None:
                c["offer:unpriceable_or_guarded"] += 1
                continue
            red = w.gain(f) - self.fee < 0
            c[f"offer:{'red' if red else 'not_red'}_{'opposite' if opposite else 'same'}"] += 1
            if not red:
                continue
            if w.choice is not None:
                c["offer:repeat_after_first"] += 1
                continue
            w.choice = {
                "seq": f["seq"],
                "index": i,
                "ts": f["ts"],
                "utc": f["utc"],
                "ready_ts": d["ready_ts"],
                "fill_spread_cap": d.get("fill_spread_cap"),
                "source": d["source"],
                "signal_side": d["side"],
                "reason": reasons,
                "parent_net": w.p["vol"] * (w.gain(f) - self.fee),
            }
            c["selected_parents"] += 1

    def frame(self, f):
        c, pre = self.c, set(f["before"])
        if (
            not all(num(f[k]) for k in ("ts", "bid", "ask"))
            or not self.valid_receipt(f)
            or not 0 < f["bid"] <= f["ask"]
            or self.prev
            and f["seq"] <= self.prev["seq"]
        ):
            raise ValueError("invalid/reserved or repeated frame")
        post = {p["id"]: p for p in f["parents"]}
        opens = {(e["engine"], e["wave_id"]) for e in f["events"] if e["type"] == "OPEN_L1"}
        closes = {
            identity(e["engine"], e["wave"]): e["wave"]
            for e in f["events"]
            if e["type"] == "CLOSE_ALL"
        }
        c["frames_seen"] += 1
        c["native_opens"] += len(opens)
        c["native_closes"] += len(closes)
        for key, w in list(self.parents.items()):
            if key not in pre:
                w.bad.add("missing_pre_state")
            old = self.prev
            if (
                old is None
                or f["seq"] != old["seq"] + 1
                or not 0 <= f["ts"] - old["ts"] <= GAP
                or not 0 <= self.elapsed_clock(f) - self.elapsed_clock(old) <= GAP
            ):
                w.bad.add("gap_or_clock")
        for key, p in post.items():
            if key not in self.parents:
                sign = 1 if p["side"] == "buy" else -1
                w = self.parents[key] = Parent(p, f, sign, action_size(p["vol"], self.cfg["econ"]))
                if (p["engine"], p["wave"]) not in opens or p["opened_at"] != f["ts"]:
                    w.bad.add("missing_open")
                if p["side"] not in ("buy", "sell") or abs(
                    p["avg"] - mark(-sign, f)
                ) > self.tolerance(p):
                    w.bad.add("entry_quote_mismatch")
                if w.qty is None:
                    w.bad.add("lot_unverified")
            w = self.parents[key]
            if (
                p["legs"] != 1
                or p["banked"]
                or p["partial"]
                or (p["vol"], p["avg"]) != (w.p["vol"], w.p["avg"])
            ):
                w.bad.add("changed_exposure")
        for key, w in self.parents.items():
            if not has_units(f):
                w.bad.add("missing_fx_or_economics")
            if w.choice and not w.action and not w.bad:
                # Never retry the first selected signal after a failed fill.
                d = w.choice
                if key not in post or key in closes:
                    w.bad.add("closed_before_action")
                elif (
                    self.elapsed_clock(f) - self.elapsed_clock(d) > MAX_DELAY
                    or f["ts"] - d["ts"] > MAX_DELAY
                    or len(post) != 1
                    or blocked_frame(f)
                ):
                    w.bad.add("delayed_or_conflicted_action")
                elif f["ts"] >= d["ready_ts"]:
                    if d["fill_spread_cap"] is not None and spread(f) > d["fill_spread_cap"]:
                        w.bad.add("action_fill_spread")
                    elif not actionable(f) or w.gain(f) - self.fee >= 0:
                        w.bad.add("not_actionable_or_no_longer_red")
                    else:
                        w.action = f
                        c["acted_parents"] += 1
            if not w.bad:
                w.mark_dd(f, self.fee)
        self.decisions(f, post)
        for key in sorted(self.parents.keys() - post.keys()):
            w = self.parents.pop(key)
            rec = closes.get(key)
            if not rec:
                w.bad.add("missing_native_exit")
            else:
                self.verify_exit(w, f, rec)
            if w.bad:
                for why in w.bad:
                    c["excluded:" + why] += 1
            elif not w.action:
                c["closed_without_selected_offer"] += 1
            else:
                d = w.choice
                nets = w.nets(f, self.fee)
                self.pairs.append(
                    {
                        "session": self.session,
                        "symbol": f["symbol"],
                        "venue": self.cfg["venue"],
                        "day": self.chart_only_day or utc_day(w.action["utc"]),
                        "open_chart_ts": w.first["ts"],
                        "action_chart_ts": w.action["ts"],
                        "exit_chart_ts": f["ts"],
                        "decision": d,
                        "id": key,
                        "parent_engine": w.p["engine"],
                        "parent_lots": w.p["vol"],
                        "action_lots": w.qty,
                        "parent_side": w.p["side"],
                        "action_seq": w.action["seq"],
                        "action_age_s": w.action["ts"] - w.p["opened_at"],
                        "action_utc": w.action["utc"],
                        "bid_ask": {
                            role: [q["bid"], q["ask"]]
                            for role, q in (("open", w.first), ("action", w.action), ("exit", f))
                        },
                        "fee_per_lot": self.fee,
                        "exit_seq": f["seq"],
                        "exit_utc": f["utc"],
                        "exit_reason": rec["exit_reason"],
                        "net": nets,
                        "stress_net": w.nets(f, self.fee, self.stress),
                        "within_parent_dd": w.dd,
                    }
                )
                c["pairs"] += 1
        self.prev = f

    def tolerance(self, p):
        scale = 1 if p["engine"].startswith("M5_") else self.cfg["price_scale"]
        return max(1e-9, 0.51 * 10 ** -self.cfg["spec"]["digits"] + 0.000051 * scale)

    def verify_exit(self, w, f, rec):
        if int(w.first["ts"] // 86400) != int(f["ts"] // 86400) or (
            self.chart_only_day is None and utc_day(w.first["utc"]) != utc_day(f["utc"])
        ):
            w.bad.add("overnight_carry_unpriced")
        if rec["exit_reason"] in ("market_freeze_halt", "limit_tp_mean") or rec[
            "exit_reason"
        ].startswith(("eof", "manual", "broker")):
            w.bad.add("non_market_or_admin_exit")
        if (
            rec["legs_count"] != 1
            or abs(rec["total_volume"] - w.p["vol"]) > 1e-7
            or rec["closed_at"] != f["ts"]
            or rec["side"] != w.p["side"]
        ):
            w.bad.add("changed_exposure_or_clock")
        price = mark(w.side, f)
        native = w.side * (price - w.p["avg"]) * w.p["vol"] * self.cfg["native_usd_per_unit"]
        if (
            abs(rec["exit_price"] - price) > self.tolerance(w.p)
            or abs(native - rec["net_pnl_usd"]) > 0.011
        ):
            w.bad.add("exit_quote_or_native_pnl_mismatch")


def reject_constant(_):
    raise ValueError("non-finite number in capture")


def session(path, fee, stress, revision, fee_overrides=None, signal_side="opposite"):
    studies, header, end = {}, None, None
    latest = -math.inf
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            r = json.loads(line, parse_constant=reject_constant)
            if r["n"] != n or end is not None:
                raise ValueError("broken journal sequence")
            k = r["kind"]
            if n == 1:
                if (
                    k != "run"
                    or r["schema"] != SCHEMA
                    or r["source"] != "independent_native_readonly"
                    or r["orders"] != 0
                    or revision
                    and r["revision"] != revision
                    or not permitted(r["utc"])
                ):
                    raise ValueError("wrong source, protocol, revision or window")
                header = r
            elif k == "end":
                end = r
            else:
                s = r["symbol"]
                if (
                    s not in header["symbols"]
                    or not permitted(r["utc"])
                    or r["utc"] < header["utc"]
                ):
                    raise ValueError("unexpected stream or reserved receipt")
                latest = max(latest, r["utc"])
                if k == "config" and s not in studies and r["model"] == header["model"]:
                    studies[s] = SymbolStudy(
                        r, header["session"], (fee_overrides or {}).get(s, fee), stress, signal_side
                    )
                elif k == "frame":
                    studies[s].frame(r)
                elif k != "seed":
                    raise ValueError("unknown/duplicate record")
    if (
        not end
        or end["session"] != header["session"]
        or set(end["coverage"]) != set(header["symbols"])
    ):
        raise ValueError("unfinished capture or missing coverage")
    if (
        end["utc"] < max(latest, header["utc"])
        or header["utc"] < T2_END
        and end["utc"] > T2_START
        and end["reason"] != "holdout_boundary"
    ):
        raise ValueError("invalid run interval")
    cover, pairs, policies = {}, [], {}
    for s, counts in end["coverage"].items():
        c = Counter(counts)
        c["pending_censored"] = end["pending_at_end"].get(s, 0)
        study = studies.get(s)
        if study:
            # Price/lot calibration can follow the market; never silently pool different
            # decision knobs (e.g. two different Gold ATRs under the same CLI model name).
            knobs = {
                k: {
                    key: v
                    for key, v in cfg.items()
                    if key not in ("usd_per_price_unit", "multiplier")
                }
                for k, cfg in study.cfg["engines"].items()
            }
            policies[s] = hashlib.sha256(json.dumps(knobs, sort_keys=True).encode()).hexdigest()
            c += study.c
            c["right_censored"] += len(study.parents)
            c["selected_censored"] += sum(w.choice is not None for w in study.parents.values())
            if set(study.parents) != set(end["open_at_end"].get(s, [])):
                raise ValueError("incomplete parent path at end")
            pairs.extend(study.pairs)
        if c["frames_seen"] != c["frames"]:
            raise ValueError("frame count mismatch")
        cover[s] = c
    return header, end, cover, pairs, policies


def result(rows):
    ans = {
        "pairs": len(rows),
        "paired_days": len({r["day"] for r in rows}),
        "actions_at_age_ge30m": sum(r["action_age_s"] >= 1800 for r in rows),
    }
    for j, arm in enumerate(ARMS):
        for key in ("net", "stress_net"):
            ans[f"{arm}_{key}"] = round(math.fsum(r[key][j] for r in rows), 4)
            if j:
                ans[f"{arm}_delta_{key}"] = round(math.fsum(r[key][j] - r[key][0] for r in rows), 4)
        ans[f"{arm}_worst_within_parent_dd"] = round(max(r["within_parent_dd"][j] for r in rows), 4)
    ans["hedge_minus_reduce"] = round(math.fsum(r["net"][2] - r["net"][1] for r in rows), 4)
    return ans


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dir", type=Path, required=True)
    p.add_argument(
        "--signal-side",
        choices=("opposite", "either"),
        default="opposite",
        help="primary: native opposite intent; either: hedge a red parent even on a same-side signal (separate sensitivity)",
    )
    p.add_argument(
        "--fee-per-lot",
        type=float,
        required=True,
        help="round-trip USD per 1.00 lot; 0 explicitly means spread only",
    )
    p.add_argument(
        "--symbol-fee",
        action="append",
        default=[],
        metavar="SYMBOL=USD",
        help="override the round-trip fee per lot for one symbol; repeatable",
    )
    p.add_argument(
        "--stress-spreads",
        type=float,
        default=0.5,
        help="extra adverse spreads per execution in stress only",
    )
    p.add_argument(
        "--pairs",
        action="store_true",
        help="also print the identities, clocks, results and reasons of paired parents",
    )
    args = p.parse_args(argv)
    if not all(num(x) and x >= 0 for x in (args.fee_per_lot, args.stress_spreads)):
        p.error("costs must be nonnegative finite")
    overrides = {}
    for raw in args.symbol_fee:
        sym, _, value = raw.partition("=")
        try:
            fee = float(value)
        except ValueError:
            p.error("--symbol-fee needs SYMBOL=USD")
        if not sym or sym in overrides or not num(fee) or fee < 0:
            p.error("invalid or duplicate --symbol-fee")
        overrides[sym] = fee
    partials = sorted(args.dir.glob("native-shadow-*.jsonl.gz.partial"))
    for path in partials:
        print(f"UNFINISHED {path.name}: not pooled (active or interrupted)", file=sys.stderr)
    paths = sorted(args.dir.glob("native-shadow-*.jsonl.gz"))
    if not paths:
        print("NO_CAPTURE: no completed native-shadow files; not a zero P/L.", file=sys.stderr)
        return 2
    ids, fingerprint, ranges, policies = set(), None, defaultdict(list), {}
    rows, coverage = [], []
    for path in paths:
        try:
            h, e, c, pairs, knobs = session(
                path,
                args.fee_per_lot,
                args.stress_spreads,
                os.environ.get("RESEARCH_REV"),
                overrides,
                args.signal_side,
            )
            sig = tuple(
                h[k]
                for k in ("revision", "model", "risk_mult", "session_hours_only", "poll_seconds")
            )
            if fingerprint is not None and sig != fingerprint or h["session"] in ids:
                raise ValueError("mixed protocols or duplicate session")
            for sym, policy in knobs.items():
                if policies.setdefault(sym, policy) != policy:
                    raise ValueError(f"mixed effective engine configuration: {sym}")
            fingerprint = sig
            ids.add(h["session"])
            for s in c:
                if any(h["utc"] < b and a < e["utc"] for a, b in ranges[s]):
                    raise ValueError("overlapping sessions for same symbol")
                ranges[s].append((h["utc"], e["utc"]))
            coverage.append((h, e, c))
            rows.extend(pairs)
        except (
            ValueError,
            OSError,
            EOFError,
            zlib.error,
            KeyError,
            TypeError,
            ArithmeticError,
        ) as exc:
            print(f"INCOMPLETE {path.name}: {exc}; no totals.", file=sys.stderr)
            return 2
    if set(overrides) - ranges.keys():
        p.error("symbol fee has no matching requested symbol in these sessions")
    print(
        "BEGIN",
        SCHEMA,
        f"revision={fingerprint[0]} model={fingerprint[1]} risk={fingerprint[2]} sessions={len(ids)} roundtrip_fee={args.fee_per_lot:g} signal_side={args.signal_side} symbol_fees={json.dumps(overrides, sort_keys=True)} stress_spreads_per_fill={args.stress_spreads:g} orders=0",
    )
    for h, end, c in coverage:
        print(
            "RUN", h["session"], utc_day(h["utc"]), f"utc={h['utc']}..{end['utc']}", end["reason"]
        )
        for s, counts in c.items():
            shown = {
                k: counts[k]
                for k in (
                    "ticks",
                    "native_opens",
                    "native_closes",
                    "decision:occupancy",
                    "admitted_with_parent",
                    "selected_parents",
                    "pairs",
                    "right_censored",
                )
            }
            print("COVER", s, json.dumps({**shown, **counts}, sort_keys=True))
    if args.pairs:
        for r in rows:
            print("PAIR", json.dumps(r, sort_keys=True))
    groups = defaultdict(list)
    for r in rows:
        groups[r["venue"], r["day"]].append(r)
        groups[r["venue"], "ALL"].append(r)
    for (venue, day), sample in sorted(groups.items()):
        print("PAIRED", venue, day, json.dumps(result(sample)))
    for venue in ("PAPER", "GOLD_SHADOW"):
        if (venue, "ALL") not in groups:
            print("NO_PAIRS", venue, "not zero profit")
    print(
        f"END pairs={len(rows)} distinct_paired_utc_days={len({r['day'] for r in rows})} (not whole-account P/L)"
    )
    return 0 if rows else 2


if __name__ == "__main__":
    raise SystemExit(main())
