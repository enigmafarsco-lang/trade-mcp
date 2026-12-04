#!/usr/bin/env python3
"""همان معامله‌های واقعی ژورنال را روی تیک‌های ضبط‌شده، با استاپ پهن‌تر، دوباره اجرا می‌کند.

ONLY READS the journal and `s1_ticks_<SYMBOL>_<YYYYMMDD>.jsonl(.gz)`.
No MT5, no network, no orders. ORDERS=0.

سؤال این است، نه بیشتر:
  «اگر استاپِ همین معامله‌ها ۱.۵ یا ۲ برابر پهن‌تر بود، نتیجه‌شان چه می‌شد؟»
پاسخ با همان تیک‌هایی سنجیده می‌شود که در زمان وقوع ثبت شده‌اند.

چرا جدا از `audit_owner_tick_wave.py`؟
  آن یکی سبک را از صفر می‌سازد (کی، کجا، چند پوزیشن). این یکی هیچ تصمیم ورودی
  نمی‌گیرد: **همان** ورود، **همان** جهت، **همان** حجم، **همان** لحظهٔ ورود از
  ژورنال خوانده می‌شود. تنها چیزی که عوض می‌شود فاصلهٔ استاپ است.

دو سیاست خروج، هر دو صریح (هیچ‌کدام «شبیه‌سازی موتور» نیست):
  horizon     همان لحظه‌ای که معاملهٔ واقعی بسته شد، بسته می‌شود. تنها تغییری که
              استاپ پهن‌تر می‌تواند بسازد: معامله‌هایی که قبل از آن لحظه به استاپ
              پهن‌تر می‌خورند. بقیه عیناً همان نتیجهٔ ثبت‌شده‌اند.
  stop-only   فقط استاپ پهن‌تر (یا سقف `--max-hold`) بسته می‌شود. تریلینگِ موتور
              مدل نمی‌شود — یعنی خوش‌بینانه‌ترین خوانش.

اعتبارسنجی که خودکار انجام می‌شود:
  با ضریب ۱.۰۰ (استاپ اصلی خودش) باید معامله‌هایی که با استاپ بسته شدند دوباره
  در همان حدود بسته شوند. اگر نشدند، یا تیک آن بازه نیست یا هم‌ترازی زمان/واحد
  اشتباه است — و در آن صورت هیچ ستون دیگری در این جدول معنی ندارد.
"""

from __future__ import annotations

import argparse
import glob
import gzip
import json
import math
import statistics
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

TICK_RE = r"s1_ticks_{sym}_{day}.jsonl"
STOPPY = ("sl", "stop", "trail")


# ---------------------------------------------------------------- input


def open_text(path: Path):
    if path.suffix == ".gz":
        return gzip.open(path, "rt", encoding="utf-8", errors="replace")
    return path.open("r", encoding="utf-8", errors="replace")


def iter_ticks(path: Path):
    """Yield (ts, bid, ask) from a tape without loading it. Ordered as written."""
    with open_text(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(r, dict):
                continue
            try:
                ts = float(r.get("ts") or 0.0)
                bid = float(r["bid"])
                ask = float(r["ask"])
            except (KeyError, TypeError, ValueError):
                continue
            if ts > 0 and bid > 0 and ask > 0 and ask >= bid:
                yield ts, bid, ask


def parse_time(raw) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    txt = str(raw).strip()
    try:
        dt = datetime.fromisoformat(txt.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        pass
    txt = txt.replace("Z", "")
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            return datetime.strptime(txt, fmt).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
    return None


# ---------------------------------------------------------------- journal


@dataclass
class Row:
    symbol: str
    side: str
    volume: float
    entry: float
    stop: float
    opened: float
    closed: float
    pnl: float
    reason: str
    hold: float
    exit_price: float | None = None
    unit: float = 100.0

    @property
    def dist(self) -> float:
        return abs(self.entry - self.stop)

    @property
    def sign(self) -> int:
        return 1 if self.side == "buy" else -1


def load_rows(path: Path) -> tuple[list[Row], dict]:
    """Read the journal. A row is usable only if the stop can be reconstructed."""
    stats = {"lines": 0, "bad_json": 0, "no_stop": 0, "no_geometry": 0,
             "zero_dist": 0, "usable": 0}
    rows: list[Row] = []
    if not path.is_file():
        return rows, stats
    with open_text(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            stats["lines"] += 1
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                stats["bad_json"] += 1
                continue
            if not isinstance(r, dict):
                stats["bad_json"] += 1
                continue
            side = str(r.get("side") or "").lower()
            if side not in ("buy", "sell"):
                stats["no_geometry"] += 1
                continue
            try:
                entry = float(r.get("avg_entry") or r.get("leg1_entry") or 0.0)
                volume = float(r.get("total_volume") or 0.0)
            except (TypeError, ValueError):
                stats["no_geometry"] += 1
                continue
            stop_raw = r.get("stop_initial")
            if stop_raw is None:
                stats["no_stop"] += 1
                continue
            try:
                stop = float(stop_raw)
            except (TypeError, ValueError):
                stats["no_stop"] += 1
                continue
            opened = parse_time(r.get("opened_at") or r.get("opened_utc"))
            closed = parse_time(r.get("closed_at") or r.get("closed_utc"))
            if not entry or not volume or opened is None or closed is None:
                stats["no_geometry"] += 1
                continue
            if abs(entry - stop) < 1e-9:
                stats["zero_dist"] += 1
                continue
            try:
                pnl = float(r.get("net_pnl_usd") or 0.0)
            except (TypeError, ValueError):
                pnl = 0.0
            try:
                hold = float(r.get("hold_seconds") or (closed - opened))
            except (TypeError, ValueError):
                hold = closed - opened
            try:
                exit_px = float(r.get("exit_price") or 0.0) or None
            except (TypeError, ValueError):
                exit_px = None
            rows.append(Row(
                symbol=str(r.get("symbol") or ""),
                side=side, volume=volume, entry=entry, stop=stop,
                opened=min(opened, closed), closed=max(opened, closed),
                pnl=pnl, reason=str(r.get("exit_reason") or ""), hold=hold,
                exit_price=exit_px,
            ))
            stats["usable"] += 1
    return rows, stats


# ---------------------------------------------------------------- simulation


@dataclass
class Variant:
    k: float
    level: float
    hit_ts: float | None = None
    hit_px: float | None = None
    exit_ts: float | None = None
    exit_px: float | None = None
    stopped: bool = False

    @property
    def done(self) -> bool:
        return self.exit_ts is not None


@dataclass
class Sim:
    row: Row
    variants: dict[float, Variant] = field(default_factory=dict)
    faithful: Variant | None = None      # original stop, exit at the journal's clock
    mark_close_px: float | None = None
    last_px: float | None = None

    def pnl(self, v: Variant, unit: float) -> float:
        if v.exit_px is None:
            return 0.0
        return (v.exit_px - self.row.entry) * self.row.sign * self.row.volume * unit


def replay(sims: list[Sim], files: list[Path], *, mode: str, max_hold: float) -> dict:
    """One chronological pass over the tapes, advancing every active trade."""
    sims.sort(key=lambda s: s.row.opened)
    nxt = 0
    active: list[Sim] = []
    ticks = 0
    backwards = 0
    prev_ts = -math.inf

    for path in files:
        for ts, bid, ask in iter_ticks(path):
            ticks += 1
            if ts < prev_ts:
                backwards += 1
            prev_ts = ts
            if not active and nxt < len(sims) and sims[nxt].row.opened > ts:
                continue                      # nothing open: skip the per-tick work
            while nxt < len(sims) and sims[nxt].row.opened <= ts:
                active.append(sims[nxt])
                nxt += 1
            if not active:
                continue
            still: list[Sim] = []
            for s in active:
                r = s.row
                px = bid if r.sign > 0 else ask
                s.last_px = px
                fv = s.faithful
                if fv is not None and not fv.done:
                    if (r.sign > 0 and px <= fv.level) or (r.sign < 0 and px >= fv.level):
                        fv.hit_ts, fv.hit_px = ts, px
                        fv.exit_ts, fv.exit_px = ts, px
                        fv.stopped = True
                    elif ts >= r.closed:
                        fv.exit_ts, fv.exit_px = ts, px
                if s.mark_close_px is None and ts >= r.closed:
                    s.mark_close_px = px
                horizon = r.closed if mode == "horizon" else r.opened + max_hold
                for v in s.variants.values():
                    if v.done:
                        continue
                    if (r.sign > 0 and px <= v.level) or (r.sign < 0 and px >= v.level):
                        v.hit_ts, v.hit_px = ts, px
                        v.exit_ts, v.exit_px = ts, px
                        v.stopped = True
                    elif ts >= horizon:
                        v.exit_ts, v.exit_px = ts, px
                keep = any(not v.done for v in s.variants.values())
                if s.faithful is not None and not s.faithful.done:
                    keep = True
                if keep:
                    still.append(s)
            active = still

    unresolved = 0
    for s in sims:
        pending = list(s.variants.values())
        if s.faithful is not None:
            pending.append(s.faithful)
        for v in pending:
            if not v.done:
                unresolved += 1
                # never resolved: mark at the last price seen (no fake win/loss)
                v.exit_ts = math.inf
                v.exit_px = s.last_px
    return {"ticks": ticks, "backwards": backwards, "unresolved": unresolved}


# ---------------------------------------------------------------- reporting


def _journal_exit_price(r: Row) -> float | None:
    return r.exit_price


def fmt_ts(ts: float | None) -> str:
    if ts is None or ts == math.inf:
        return "end"
    return f"{datetime.fromtimestamp(ts, timezone.utc):%m-%d %H:%M:%S}"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Replay the journal's own trades on recorded ticks with wider stops.",
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    p.add_argument("--logs-dir", required=True,
                   help="directory with s1_ticks_<SYM>_<YYYYMMDD>.jsonl(.gz)")
    p.add_argument("--journal", required=True, help="engine journal (.jsonl)")
    p.add_argument("--symbol", default="", help="only this symbol (default: all in the journal)")
    p.add_argument("--stops", nargs="+", type=float, default=[1.0, 1.5, 2.0],
                   help="stop-distance multiples of the original (1.0 = unchanged)")
    p.add_argument("--mode", choices=["stop-only", "horizon"], default="stop-only",
                   help="stop-only (default): the trade runs until the tested stop or "
                        "--max-hold; this is the only mode that can answer a WIDER stop. "
                        "horizon: exit at the real trade's own clock - valid only for "
                        "TIGHTER stops because a journal stop-out closes exactly at the "
                        "touch, so a wider stop there is identical by construction")
    p.add_argument("--max-hold", type=float, default=14400.0,
                   help="stop-only mode: force a close after this many seconds")
    p.add_argument("--usd-per-unit", type=float, default=100.0,
                   help="$ per 1.0 price move per 1.0 lot (XAU=100, NAS100=1, US30=1...)")
    p.add_argument("--min-rows", type=int, default=30,
                   help="refuse to report below this many usable rows")
    p.add_argument("--show-trades", action="store_true",
                   help="append the first 40 trades side by side for eyeballing")
    p.add_argument("--csv", default="", help="write one line per trade per stop here")
    p.add_argument("--json", default="", help="write the summary here")
    a = p.parse_args(argv)

    jpath = Path(a.journal).expanduser()
    if not jpath.is_file():
        print(f"ERROR: journal not found: {jpath}", file=sys.stderr)
        return 2
    rows, stats = load_rows(jpath)
    if a.symbol:
        rows = [r for r in rows if r.symbol == a.symbol]
    rows.sort(key=lambda r: r.opened)

    print("=" * 86)
    print(f"journal replay   {jpath}")
    print("=" * 86)
    print(f"lines {stats['lines']:,}   usable {stats['usable']:,}   "
          f"no stop_initial {stats['no_stop']:,}   no geometry {stats['no_geometry']:,}   "
          f"bad json {stats['bad_json']:,}")
    if not rows:
        print("\nNo usable row. A row needs side, avg_entry, total_volume, "
              "opened_at, closed_at and stop_initial.")
        print("Run `audit_owner_tick_wave.py --inspect` first to see which journal has them.")
        return 2
    if stats["no_stop"] > 0.5 * max(stats["lines"], 1):
        print(f"  {stats['no_stop']:,} of {stats['lines']:,} lines have no stop_initial.")
        print("  This journal cannot answer a stop-width question AT ALL - not a weak")
        print("  answer, no answer. Wait for the driver to write stop_initial.")

    by_reason: dict[str, int] = {}
    for r in rows:
        key = r.reason or "(empty)"
        by_reason[key] = by_reason.get(key, 0) + 1
    print("exit reasons: " + ", ".join(f"{k}({v})" for k, v in
                                       sorted(by_reason.items(), key=lambda kv: -kv[1])))
    print(f"symbols     : " + ", ".join(
        f"{s}({n})" for s, n in sorted(
            {s: sum(1 for r in rows if r.symbol == s) for s in {r.symbol for r in rows}}.items(),
            key=lambda kv: -kv[1])))

    if len(rows) < a.min_rows:
        print()
        print(f"STOP: {len(rows)} usable rows, need {a.min_rows} (--min-rows).")
        print("A stop-width verdict from fewer rows is noise, not a result.")
        print("Wait for the journal to accumulate, then run this again.")
        return 2

    # ---- which tapes do we need?
    row_days = {id(r): _day_set(r) for r in rows}
    days: set[str] = set().union(*row_days.values()) if row_days else set()
    root = Path(a.logs_dir).expanduser()
    files: list[Path] = []
    missing: list[str] = []
    for day in sorted(days):
        syms = {r.symbol for r in rows if day in row_days[id(r)]}
        found = []
        for sym in syms:
            got = sorted(glob.glob(str(root / TICK_RE.format(sym=sym, day=day))))
            got += sorted(glob.glob(str(root / (TICK_RE.format(sym=sym, day=day) + ".gz"))))
            found.extend(Path(g) for g in got)
        if not found:
            missing.append(day)
        files.extend(sorted(found))

    print(f"tapes       : {len(files)} file(s) for {len(days)} day(s)")
    if missing:
        print(f"              missing tick day(s): {', '.join(missing)}")
    if not files:
        print("\nNo tick file for any journal day under this root. Nothing to replay.")
        return 2

    # ---- build the simulations
    unit = a.usd_per_unit
    sims: list[Sim] = []
    for r in rows:
        s = Sim(row=r)
        for k in sorted(set(a.stops)):
            level = r.entry - k * r.dist if r.sign > 0 else r.entry + k * r.dist
            s.variants[k] = Variant(k=k, level=level)
        # faithful reference: original stop level, exit at the journal's own clock.
        # It ignores --mode and --max-hold so the validation always describes the
        # experiment the tape and the journal are supposed to agree on.
        s.faithful = Variant(k=1.0, level=r.stop)
        sims.append(s)

    if a.mode == "horizon" and any(k > 1.0 for k in a.stops):
        print("REFUSING: --mode horizon with a stop wider than 1.00x cannot change")
        print("anything. A trade that closed on its stop closed exactly when the tape")
        print("touched that level; a wider level is never touched before that moment,")
        print("so the result is identical by construction and the table would lie by")
        print("looking harmless. Use the default --mode stop-only for wider stops, or")
        print("horizon with --stops 0.6 0.8 1.0 for tighter ones.")
        return 2
    print(f"mode        : {a.mode}"
          + (f"   max-hold {a.max_hold/3600:.1f}h" if a.mode == "stop-only" else ""))
    print(f"unit        : ${unit:g} per 1.0 price move per 1.0 lot "
          f"(override with --usd-per-unit)")
    print("replaying ...", end="", flush=True)
    info = replay(sims, files, mode=a.mode, max_hold=a.max_hold)
    print(f" {info['ticks']:,} ticks")
    if info["backwards"]:
        print(f"note        : {info['backwards']:,} ticks went backwards in time "
              f"(unsorted tape); the stop search may be off by that much.")
    if info["unresolved"]:
        print(f"note        : {info['unresolved']} variant(s) never saw an exit tick; "
              f"marked at the last price.")

    # ---- validation on the unchanged stop
    orig = [s for s in sims if s.faithful is not None]
    stop_like = [s for s in orig if any(t in s.row.reason.lower() for t in STOPPY)]
    print()
    print("validation - does the tape agree with the journal at all?")
    # 1) the tape price at the journal's own exit time vs the journal's exit price
    px_err = []
    for s in sims:
        if s.mark_close_px is None:
            continue
        jx = _journal_exit_price(s.row)
        if jx is None:
            continue
        px_err.append(abs(s.mark_close_px - jx))
    if px_err:
        med = statistics.median(px_err)
        p90 = sorted(px_err)[int(0.9 * len(px_err)) - 1]
        print(f"  tape-vs-journal exit price: median {med:.3f}  p90 {p90:.3f}  "
              f"(n={len(px_err):,})")
        if med > max(0.5, 0.002 * abs(rows[0].entry)):
            print("  WARNING: the tape price at the journal's exit time is far from the")
            print("  journal's exit price. Wrong day, wrong unit or a price-scale mismatch;")
            print("  nothing below this line can be trusted until that is fixed.")
    # 2) do the journal's stop-outs actually touch the stop level on the tape?
    hit_frac = sum(1 for s in stop_like if s.faithful.stopped) / max(len(stop_like), 1)
    print(f"  journal stop-outs re-hit on the tape at the SAME level: "
          f"{hit_frac*100:.0f}% of {len(stop_like):,}")
    if stop_like and hit_frac < 0.5:
        print("  WARNING: fewer than half reproduce. That is expected if the engine")
        print("  trailed its stop; it is fatal if the days or the price unit are wrong.")
    # 3) the opposite error: trades the journal did NOT stop out, but the tape
    #    touches the original stop level. A trail only moves away from the entry,
    #    so this must be ~0. A big number means the entry price or the level is off.
    not_stop_like = [s for s in orig
                     if not any(t in s.row.reason.lower() for t in STOPPY)]
    false_stop = [s for s in not_stop_like if s.faithful.stopped]
    if not_stop_like:
        frac = 100.0 * len(false_stop) / len(not_stop_like)
        print(f"  false stops at 1.00x (journal did NOT stop out): "
              f"{frac:.0f}% of {len(not_stop_like):,}")
        if frac > 20.0:
            print("  WARNING: the tape is hitting the original stop on trades the engine")
            print("  did not stop out. Either avg_entry is not the fill price, or the")
            print("  price units differ (journal in points, tape in price). Fix that")
            print("  before reading any wider-stop number.")

    # ---- table
    head = (f"{'stop':>6} {'trades':>7} {'stopped':>8} {'net$':>10} "
            f"{'vs journal':>11} {'better':>7} {'worse':>6} {'median hold':>12}")
    print()
    print(head)
    print("-" * len(head))
    summary: dict[str, dict] = {}
    per_trade: list[dict] = []
    journal_net = sum(r.pnl for r in rows)

    for k in sorted(set(a.stops)):
        net = 0.0
        stopped = 0
        better = worse = same = 0
        holds: list[float] = []
        seen_journal = 0.0
        seen = 0
        for s in sims:
            v = s.variants.get(k)
            if v is None:
                continue
            seen += 1
            seen_journal += s.row.pnl
            pnl = s.pnl(v, unit)
            net += pnl
            if v.stopped:
                stopped += 1
            delta = pnl - s.row.pnl
            if delta > 0.005:
                better += 1
            elif delta < -0.005:
                worse += 1
            else:
                same += 1
            if v.exit_ts is not None and v.exit_ts != math.inf:
                holds.append(max(0.0, v.exit_ts - s.row.opened))
            per_trade.append({"symbol": s.row.symbol, "side": s.row.side, "opened": s.row.opened,
                              "k": k, "entry": s.row.entry, "stop": s.row.stop,
                              "level": v.level, "stopped": v.stopped,
                              "exit_px": v.exit_px, "exit_ts": v.exit_ts,
                              "pnl": round(pnl, 4), "journal_pnl": s.row.pnl,
                              "delta": round(delta, 4), "reason": s.row.reason})
        delta_total = net - seen_journal
        summary[f"k{k:g}"] = {
            "trades": seen, "stopped": stopped, "net_usd": round(net, 2),
            "journal_net_usd": round(seen_journal, 2), "delta_usd": round(delta_total, 2),
            "better": better, "worse": worse, "same": same,
            "median_hold_sec": round(statistics.median(holds), 1) if holds else 0.0,
        }
        print(f"{k:>6.2f} {seen:>7} {stopped:>8} {net:>10.2f} "
              f"{delta_total:>+11.2f} {better:>7} {worse:>6} "
              f"{(statistics.median(holds) if holds else 0.0):>12.1f}")

    print()
    print("what a wider stop does to the journal's own stop-outs:")
    head2 = (f"{'stop':>6} {'stop-outs saved':>16} {'saved & green':>14} "
             f"{'saved & red':>12} {'extra loss on the rest':>22}")
    print(head2)
    print("-" * len(head2))
    for k in sorted(set(a.stops)):
        if k <= 1.0:
            continue
        saved = green = red = 0
        extra = 0.0
        for s in sims:
            v = s.variants.get(k)
            if v is None or s.faithful is None:
                continue
            if not any(t in s.row.reason.lower() for t in STOPPY):
                continue
            now = s.pnl(v, unit)
            if not v.stopped:
                saved += 1
                if now > 0:
                    green += 1
                elif now < 0:
                    red += 1
            else:
                extra += min(0.0, now - s.row.pnl)
        print(f"{k:>6.2f} {saved:>16} {green:>14} {red:>12} {extra:>22.2f}")
    print("  'saved' = trades the wider stop did NOT close. 'green' among them = the")
    print("  trade really was a winner that the tight stop cut. 'extra loss' = the ones")
    print("  still stopped, now paying the wider distance. If extra loss grows faster")
    print("  than the saved-green P&L, the wider stop is a cost, not an improvement.")

    print()
    print(f"journal itself: {len(rows):,} trades, net {journal_net:+.2f}$ "
          f"(its own net_pnl_usd, no fee model)")
    print("'vs journal' is the honest column: the same trades, only the stop changed.")
    print("Rows below include trades the journal closed on a TARGET/trail, which under")
    print("stop-only have no equivalent exit - their dollars are not comparable. The")
    print("decision table is the stop-out table that follows.")
    if a.mode == "horizon":
        print("Under 'horizon' every trade that never reaches the wider stop is IDENTICAL")
        print("to the journal by construction — so a positive delta can only come from")
        print("stop-outs that the wider stop avoided, and a negative one from trades that")
        print("reached the wider level before their real exit.")
    else:
        print("Under 'stop-only' there is no trailing exit at all, so a positive delta")
        print("means 'the stop was too tight', not 'the engine would make this money'.")
    print()
    print("این آزمون فقط خواندن است. هیچ سفارشی نمی‌فرستد.")
    print("کوچک‌ترین نمونهٔ معتبر ۳۰ ردیف است؛ کمتر از آن نویز است نه نتیجه.")

    out = {"journal": str(jpath), "mode": a.mode, "unit": unit,
           "usable_rows": len(rows), "journal_net_usd": round(journal_net, 2),
           "exit_reasons": by_reason, "variants": summary,
           "ticks": info["ticks"], "unresolved": info["unresolved"]}
    if a.show_trades:
        print()
        print("per-trade appendix (first 40):")
        head3 = (f"{'sym':>10} {'side':>5} {'opened':>14} {'entry':>9} "
                 f"{'stop':>9} {'journal$':>9} " + " ".join(f"{k:>8.2f}x"
                                                           for k in sorted(set(a.stops))))
        print(head3)
        print("-" * len(head3))
        by_row: dict[int, dict] = {}
        for rec in per_trade:
            key = int(rec["opened"])
            by_row.setdefault(key, {})[rec["k"]] = rec
        for s_ in sims[:40]:
            key = int(s_.row.opened)
            cells = " ".join(
                f"{(by_row.get(key, {}).get(k, {}).get('pnl', float('nan'))):>9.2f}"
                for k in sorted(set(a.stops)))
            print(f"{s_.row.symbol:>10} {s_.row.side:>5} {fmt_ts(s_.row.opened):>14} "
                  f"{s_.row.entry:>9.2f} {s_.row.stop:>9.2f} {s_.row.pnl:>9.2f} {cells}")

    if a.json:
        Path(a.json).write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n",
                                encoding="utf-8")
    if a.csv:
        import csv
        with Path(a.csv).open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(per_trade[0]))
            w.writeheader()
            w.writerows(per_trade)
    return 0


def _day_set(r: Row) -> set[str]:
    out = set()
    d = datetime.fromtimestamp(r.opened, timezone.utc).date()
    end = datetime.fromtimestamp(r.closed, timezone.utc).date()
    while d <= end:
        out.add(d.strftime("%Y%m%d"))
        d += timedelta(days=1)
    return out


if __name__ == "__main__":
    raise SystemExit(main())
