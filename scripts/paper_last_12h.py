"""Run the live engine on the saved Alpari data and say whether it traded — or not.

One command, one report, no app:

    python3 scripts/paper_last_12h.py                     # 12 h, all four symbols
    python3 scripts/paper_last_12h.py --hours 6 BITCOIN_i
    python3 scripts/paper_last_12h.py --hours 12 --json /tmp/rep.json

It reads what is already on disk (the M1 export in the MT5 Files folder, or saved
tick files), feeds the same engine the live trader runs, bar by bar, and prints:

    per symbol:  PAPER TRADED / NO TRADE / CANNOT RUN (and why, with evidence)

No MetaTrader process, no EA, no Studio, no order. The replay's broker only
records what the engine *would* have sent.

The lot sizing uses the broker's own symbol numbers that the live engine printed
at its last start ("spec: {...}" line in trader.log) or a saved live-specs JSON.
If neither exists it refuses — invented contract_size would size every lot wrong
while still looking successful.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

WORKERS = {"gold_demo": "XAUUSD_i", "brent_demo": "BRN_i",
           "btc_demo": "BITCOIN_i", "eth_demo": "ETHEREUM_i"}
STATE = {"XAUUSD_i": "live_state", "BRN_i": "live_state_brent",
         "BITCOIN_i": "live_state_btc", "ETHEREUM_i": "live_state_eth"}
DEFAULT_FILES = ("/media/joshua/Linux/Trade/MT5/prefix/drive_c/Program Files/"
                 "MetaTrader 5/MQL5/Files")
SPEC_KEYS = ("trade_contract_size", "trade_tick_size", "trade_tick_value",
             "point", "digits", "volume_min", "volume_step", "volume_max",
             "currency_profit", "trade_calc_mode")


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Paper-check the live engine on saved data")
    ap.add_argument("symbols", nargs="*", help="XAUUSD_i BRN_i BITCOIN_i ETHEREUM_i")
    ap.add_argument("--hours", type=float, default=12.0)
    ap.add_argument("--files-dir", default="")
    ap.add_argument("--workers", default="", help="api: 'gold_demo,btc_demo' (the panel uses this)")
    ap.add_argument("--source", default="files",
                    help="files = MQL5/Files (export/ticks); logs = the tick recorder's logs/")
    ap.add_argument("--root", default="", help="checkout to read layouts/logs from")
    ap.add_argument("--now", type=float, default=0.0,
                    help="pretend it is this epoch (tests; default: the real clock)")
    ap.add_argument("--end", type=float, default=0.0,
                    help="end the window this many hours before the newest saved bar")
    ap.add_argument("--json", default="")
    return ap.parse_args(argv)


def resolve_files_dir(explicit: str = "") -> str:
    if explicit:
        return explicit
    for name in ("TRADE_MCP_FILES_DIR", "FILES_DIR"):
        if os.environ.get(name):
            return os.environ[name]
    if Path(DEFAULT_FILES).is_dir():
        return DEFAULT_FILES
    for hit in glob.glob(str(Path.home() / "*" / "MetaTrader 5" / "MQL5" / "Files")):
        return hit
    return ""


_SYMBOL_LINE = re.compile(
    r"symbol (?P<sym>\S+): digits=(?P<digits>\d+)\s+"
    r"vol (?P<vmin>[0-9.eE+-]+)\.\.(?P<vmax>[0-9.eE+-]+) step (?P<vstep>[0-9.eE+-]+)\s+"
    r"contract=(?P<contract>[0-9.eE+-]+)\s+"
    r"tick_value=(?P<tvalue>[0-9.eE+-]+)\s+"
    r"tick_size=(?P<tsize>[0-9.eE+-]+)")
_POINT_RE = re.compile(r"point=([0-9.eE+-]+)")


def _spec_from_symbol_line(line: str, symbol: str) -> dict:
    """The older log format: one "symbol X: digits=… contract=… " line."""
    m = _SYMBOL_LINE.search(line)
    if not m or m.group("sym") != symbol:
        return {}
    g = m.groupdict()
    point = _POINT_RE.search(line)
    tsize = float(g["tsize"])
    return {"trade_contract_size": float(g["contract"]),
            "trade_tick_size": tsize,
            "trade_tick_value": float(g["tvalue"]),
            "point": float(point.group(1)) if point else tsize,
            "digits": int(g["digits"]),
            "volume_min": float(g["vmin"]), "volume_max": float(g["vmax"]),
            "volume_step": float(g["vstep"]),
            "currency_profit": "USD"}


def _files_dir_glob(pattern: str) -> list[Path]:
    """Sidecar files live next to the CSVs, wherever --files-dir points."""
    d = globals().get("_SPEC_DIR")
    if not d:
        return []
    return sorted(Path(d).glob(pattern))


def symbol_spec(root: Path, symbol: str, files_dir: str = "") -> tuple[dict, str]:
    """The broker's own numbers for this symbol, and where they came from."""
    # 1. the live engine's own log line (it prints what it sizes with)
    log = root / "champions-offline" / STATE.get(symbol, "live_state") / "trader.log"
    if log.is_file():
        try:
            text = log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        for line in reversed(text.splitlines()[-4000:]):
            i = line.find("spec: {")
            if i < 0:
                continue
            try:
                row = json.loads(line[i + len("spec: "):])
            except json.JSONDecodeError:
                continue
            if row.get("symbol") == symbol:
                spec = {k: row.get(k) for k in SPEC_KEYS if row.get(k) is not None}
                if all(spec.get(k) for k in ("trade_contract_size", "trade_tick_size",
                                             "trade_tick_value", "point")):
                    return spec, f"the engine's own log ({log.name})"
        # the older single-line format, still in the log of an engine that has
        # been running since before the JSON line existed
        for line in reversed(text.splitlines()[-4000:]):
            spec = _spec_from_symbol_line(line, symbol)
            if spec:
                return spec, f"the engine's own log, older line format ({log.name})"
    # 1b. the .spec.json the exporter writes beside each CSV: the broker's own
    # numbers (contract, tick size/value, point, digits, volumes) straight from
    # symbol_info, so a fresh export needs no running engine to size lots.
    globals()["_SPEC_DIR"] = files_dir
    for pat in (f"{symbol}_*fresh*.spec.json", f"{symbol}_m1_*.spec.json",
                f"{symbol}_M1*.spec.json"):
        for path in sorted(_files_dir_glob(pat)):
            try:
                row = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if row.get("symbol") and str(row["symbol"]) != symbol:
                continue
            spec = {k: row.get(k) for k in SPEC_KEYS if row.get(k) is not None}
            if all(spec.get(k) for k in ("trade_contract_size", "trade_tick_size",
                                         "trade_tick_value", "point")):
                return spec, f"the exporter's sidecar ({path.name})"
    # 2. a live specs dump written by the multi-symbol audit
    for path in (root / "champions-offline").glob("*live_specs*.json"):
        try:
            row = (json.loads(path.read_text()).get("symbols") or {}).get(symbol) or {}
        except (OSError, json.JSONDecodeError):
            continue
        if row.get("contract_size") and row.get("tick_value") and row.get("tick_size"):
            return {"trade_contract_size": row["contract_size"],
                    "trade_tick_size": row["tick_size"],
                    "trade_tick_value": row["tick_value"],
                    "point": row.get("tick_size"), "digits": row.get("digits"),
                    "volume_min": row.get("volume_min"),
                    "volume_step": row.get("volume_step"),
                    "currency_profit": row.get("currency_profit")}, str(path)
    return {}, ""


def layout_for(root: Path, symbol: str) -> tuple[dict | None, str]:
    path = root / "champions-offline" / STATE.get(symbol, "live_state") / "layout.json"
    if not path.is_file():
        return None, ""
    try:
        layout = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, str(path)
    if layout.get("symbol") and str(layout["symbol"]) != symbol:
        return None, f"{path} (belongs to {layout['symbol']})"
    return layout, str(path)


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def report(res: dict, *, hours: float) -> dict:
    """Turn a replay result into the sentence the operator asked for."""
    out = {"symbol": res.get("symbol"), "hours": hours,
           "window_anchored_to": res.get("window_anchored_to"),
           "source": res.get("source") or "", "files": res.get("files") or [],
           "data": res.get("data"), "notes": res.get("notes") or [],
           "layout_file": res.get("layout_file"), "spec_source": res.get("spec_source"),
           "data_age": res.get("data_age")}
    if not res.get("ok"):
        out.update({"verdict": "CANNOT RUN", "reason": res.get("error") or "unknown",
                    "needs": res.get("needs") or []})
        return out
    trades = res.get("trades") or []
    out["trades"] = trades
    out["orders"] = res.get("orders")
    out["mothers"], out["children"] = res.get("mothers"), res.get("children")
    out["mothers_skipped"] = res.get("mothers_skipped") or 0
    out["vetoes"] = res.get("vetoes") or []
    out["engines"] = res.get("engines") or []
    out["stats"] = res.get("stats") or {}
    open_now = [t for t in trades if not t.get("closed_utc")]
    out["open_now"] = len(open_now)
    if trades:
        out.update({"verdict": "PAPER TRADED",
                    "reason": (f"{len(trades)} order(s): {res.get('mothers')} mother(s) + "
                               f"{res.get('children')} child entries, {len(open_now)} "
                               f"still open at the end of the window — all virtual, "
                               f"no broker was touched")})
    else:
        why = (f"{out['mothers_skipped']} mother signal(s) were vetoed before any "
               f"order" + (f": {'; '.join(out['vetoes'])}" if out["vetoes"] else "")
               if out["mothers_skipped"] else
               ("the engine found no mother signal in these bars"
                + (f" (looking: {', '.join(out['engines'])})"
                   if out["engines"] else "")))
        out.update({"verdict": "NO TRADE",
                    "reason": (f"the engine ran over these bars and opened nothing; "
                               f"{why}. The bars and the layout above are the "
                               f"evidence, not a claim")})
    return out


TEHRAN = timezone(timedelta(hours=3, minutes=30))


def _tehran_from_utc(stamp: str | None) -> str | None:
    """"2026-12-10 07:20" (UTC) -> "2026-12-10 10:50" Tehran, or None."""
    if not stamp:
        return None
    try:
        d = datetime.strptime(stamp, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return d.astimezone(TEHRAN).strftime("%Y-%m-%d %H:%M")


def _tehran(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=TEHRAN).strftime("%Y-%m-%d %H:%M")


def _age_line(newest: float) -> str:
    behind = time.time() - float(newest)
    h = behind / 3600.0
    return (f"the newest saved bar is {_tehran(newest)} Tehran — {h:.1f} h before "
            f"now: no bar after it exists on disk, so this window ends there, "
            f"not at the wall clock")


def data_anchor(files_dir: str, symbol: str) -> float:
    """The newest M1 bar time saved for this symbol (0 = nothing to anchor on).

    Per symbol, not one clock for all four: their XAU/BRN exports stop at 07:25Z
    and BTC/ETH at 09:33Z, and a single shared end would leave XAU and BRN with
    a two-hour hole at the end of their window.
    """
    from trade_mcp import tape_replay as tr

    _path, newest = tr.newest_saved_bar(files_dir, symbol)
    return newest


def run(symbols: list[str], *, hours: float, files_dir: str, root: Path = ROOT,
        source: str = "files", now: float | None = None,
        end: float | None = None) -> list[dict]:
    """--end: the same saved data, a window that ends N hours earlier."""
    from trade_mcp import tape_replay as tr

    fd = resolve_files_dir(files_dir)
    if source == "logs":
        fd = str(root / "logs")
    fixed_now = now          # --now (or an API call): one clock, as asked
    # The saved data is the clock we can trust: their CSVs end 2026-12-10, so a
    # window ending "now" (2026-12-11) can never contain a bar. Ending each
    # symbol's window at its own newest saved bar is the same N hours of DATA,
    # and the report says which bar it ended on.
    out = []
    for symbol in symbols:
        anchored = None
        if fixed_now is None:
            newest = data_anchor(fd, symbol) if fd else 0.0
            if newest:
                anchored = newest + 60.0 - float(end or 0.0) * 3600.0
                now = anchored
        else:
            now = fixed_now
        if not fd:
            out.append({"symbol": symbol, "hours": hours, "verdict": "CANNOT RUN",
                        "reason": "no MQL5/Files folder (pass --files-dir)", "needs": []})
            continue
        layout, layout_path = layout_for(root, symbol)
        spec, spec_source = symbol_spec(root, symbol, fd)
        res = tr.replay_window(
            fd, symbol, hours=hours, layout=layout, symbol_spec=spec or None,
            end_ts=(float(now) if anchored else None),
            **({"now_fn": (lambda: float(now))} if now else {}))
        if anchored:
            res["window_anchored_to"] = _iso(anchored)
            if not end and newest and newest < time.time() - 2 * 3600:
                # --end 0 must not be mistaken for "up to now": the file stops
                # long before the clock, and that is the first thing to say.
                res["data_age"] = _age_line(newest)
                res.setdefault("notes", []).insert(0, res["data_age"])
            if end:
                res.setdefault("notes", []).append(
                    f"window ends {end:g}h before the newest saved bar"
                    f" ({_iso(anchored)}), not at it: --end {end:g}")
            else:
                res.setdefault("notes", []).append(
                    f"window ends at the newest saved bar ({_iso(anchored)}), "
                    f"not the wall clock: the saved data stops there")
        res["spec_source"] = spec_source
        res["layout_file"] = layout_path
        rep = report(res, hours=hours)
        last = (rep.get("data") or {}).get("last_utc")
        if last:
            rep["data"]["last_utc_tehran"] = _tehran_from_utc(last)
        for tr_ in rep.get("trades") or []:
            tr_["opened_tehran"] = _tehran_from_utc(tr_.get("opened_utc"))
        out.append(rep)
    return out


FA_VERDICT = {
    "PAPER TRADED": "پیپر: بله — {n} سفارش مجازی روی همین داده‌ها",
    "NO TRADE": "پیپر: خیر — موتور روی این بارها سفارشی نگرفت",
    "CANNOT RUN": "پیپر: قابل اجرا نیست (دلیل بالا)",
}


def _fa(rep: dict) -> str:
    tmpl = FA_VERDICT.get(rep["verdict"], rep["verdict"])
    return tmpl.format(n=len(rep.get("trades") or []),
                       why=rep.get("reason") or "")


def _fmt(rep: dict) -> str:
    lines = [f"=== {rep['symbol']} · {rep['hours']:g}h · {rep['verdict']}"]
    data = rep.get("data") or {}
    if data:
        lines.append(f"    data: {data.get('bars')} M1 bars, {data.get('first_utc')}Z .. "
                     f"{data.get('last_utc')}Z  ·  in window: {data.get('in_window')}")
        if data.get("last_utc_tehran"):
            lines.append(f"    Tehran: data ends {data['last_utc_tehran']}")
        if data.get("coverage"):
            lines.append(f"    coverage: {data['coverage']}")
    if rep.get("window_anchored_to"):
        lines.append(f"    window: {rep['hours']:g}h ending {rep['window_anchored_to']}Z "
                     f"(newest saved bar, not the wall clock)")
    if rep.get("source"):
        lines.append(f"    source: {rep['source']}")
    for f in rep.get("files") or []:
        lines.append(f"    file: {f}")
    lines.append(f"    layout: {rep.get('layout_file') or '—'}")
    lines.append(f"    spec: {rep.get('spec_source') or 'not found -> refusing to guess lots'}")
    if rep.get("data_age"):
        lines.append(f"    ! {rep['data_age']}")
    for n in rep.get("notes") or []:
        if n and n == rep.get("data_age"):
            continue                      # printed above, with the "!"
        if rep["verdict"] == "CANNOT RUN" and n and n in (rep.get("reason") or ""):
            continue
        lines.append(f"    note: {n}")
    for t in rep.get("trades") or []:
        # the stop the engine set was measured from the level, not from the fill
        d = t.get("sl_dist_from_entry") or t.get("sl_dist")
        if d is None or d <= 0:
            continue
        px = float(t.get("price") or 0.0)
        if px and (d > px * 0.2 or d < px * 0.0002):
            lines.append(f"    ! the stop of {t['comment']} is {d:,.2f} away from "
                         f"a {px:,.2f} price: check the symbol spec above "
                         f"(contract/tick) before believing the lot size")
    if rep["verdict"] == "CANNOT RUN":
        lines.append(f"    reason: {rep.get('reason')}")
        lines.append(f"    {_fa(rep)}")
        return "\n".join(lines)
    skipped = rep.get("mothers_skipped") or 0
    lines.append(f"    mothers={rep.get('mothers')} children={rep.get('children')} "
                 f"orders={rep.get('orders')}"
                 + (f"  ·  {skipped} mother signal(s) vetoed before any order"
                    if skipped else ""))
    for v in rep.get("vetoes") or []:
        lines.append(f"      vetoed: {v}")
    if rep.get("engines"):
        lines.append(f"    engines: {', '.join(rep['engines'])}")
    for t in (rep.get("trades") or [])[:25]:
        at = (f"at {float(t['price']):,.2f}, sl {float(t['sl_dist']):,.2f} away"
              if t.get("price") and t.get("sl_dist") is not None else f"sl={t['sl']}")
        th = f"  ({t['opened_tehran']} Tehran)" if t.get("opened_tehran") else ""
        lines.append(f"    {t['opened_utc']}Z  {t['side']:<4} {t['volume']}  {at}  "
                     f"{t['comment']}  -> "
                     f"{'closed ' + t['closed_utc'] + 'Z' if t['closed_utc'] else 'still open'} "
                     f"{t.get('why_closed') or ''}{th}")
    everything = rep.get("orders") or 0
    if everything > 25:
        lines.append(f"    ... {everything - 25} more order(s) not printed "
                     f"(the full list is in --json)")
    lines.append(f"    verdict: {rep['verdict']} — {rep.get('reason')}")
    lines.append(f"    {_fa(rep)}")
    return "\n".join(lines)


def main(argv=None) -> int:
    a = parse_args(argv)
    symbols = [s.strip() for s in a.symbols if s.strip()]
    if a.workers:
        symbols = [WORKERS[w] for w in a.workers.split(",") if w.strip() in WORKERS] or symbols
    if not symbols:
        symbols = list(WORKERS.values())
    print(f"saved-data paper check · {' '.join(symbols)} · last {a.hours:g}h · "
          f"nothing is sent to MetaTrader", flush=True)
    reps = run(symbols, hours=a.hours, files_dir=a.files_dir, source=a.source,
               root=Path(a.root).resolve() if a.root else ROOT, end=a.end,
               now=a.now or (float(os.environ["PAPER_NOW"])
                             if os.environ.get("PAPER_NOW") else None))
    for rep in reps:
        print("", flush=True)
        print(_fmt(rep), flush=True)
    traded = [r["symbol"] for r in reps if r["verdict"] == "PAPER TRADED"]
    none = [r["symbol"] for r in reps if r["verdict"] == "NO TRADE"]
    cant = [r["symbol"] for r in reps if r["verdict"] == "CANNOT RUN"]
    print("\n=== SUMMARY", flush=True)
    print(f"    PAPER TRADED : {', '.join(traded) or '—'}", flush=True)
    print(f"    NO TRADE     : {', '.join(none) or '—'}", flush=True)
    print(f"    CANNOT RUN   : {', '.join(cant) or '—'}", flush=True)
    if cant:
        print(f"    note: {', '.join(cant)} could not be run — the reason is printed "
              f"above each one; no data was invented to fill the gap", flush=True)
    if a.json:
        Path(a.json).write_text(json.dumps(
            {"hours": a.hours, "symbols": reps,
             "summary": {"traded": traded, "no_trade": none, "cannot_run": cant}},
            ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"    wrote {a.json}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
