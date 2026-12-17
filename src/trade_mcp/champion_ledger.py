"""Persistent trade ledger for the champion engines (Gold, Brent, Bitcoin, Ethereum).

Two sources, merged per day:

1. The engines' own logs: ``champions-offline/live_state*/trader.log``.
   Every mother/child decision, skip, close and safety action is a line in
   these files, so the history survives restarts and works offline.
2. MT5 deal history (optional): the ``history_deals`` command of the
   TradeMCPFile EA, filtered to the champion magic numbers. This is the only
   source for the closing price and profit of a trade whose engine has been
   stopped before it closed.

Times: the engine logs are UTC (``Z``). MT5 deal times are broker server
time, returned as the raw server epoch, so they are shown labelled "srv"
with the measured offset (``srv_label`` = ``UTC+3`` etc.) instead of being
mixed into the Tehran column. Tehran = UTC+03:30.

Connection noise: a bridge timeout repeats once per poll, so ``loop_error``
lines are collapsed into one row per outage window (``errors`` + first/last
time) instead of burying the real trades in thousands of identical rows.
"""
from __future__ import annotations

import math
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from trade_mcp.broker_clock import offset_label, probe_ea

TEHRAN = ZoneInfo("Asia/Tehran")

# live_state directory -> symbol (same mapping as studio _CHAMPION_ENGINES)
ENGINE_DIRS = {
    "live_state": "XAUUSD_i",
    "live_state_brent": "BRN_i",
    "live_state_btc": "BITCOIN_i",
    "live_state_eth": "ETHEREUM_i",
}
CHAMPION_MAGICS = {770101, 770102, 770201, 770202, 770301, 770302, 770401, 770402}

LINE_RE = re.compile(r"^\[(?P<ts>[^\]]+)\]\s?(?P<msg>.*)$")
RULES: list[tuple[str, re.Pattern[str]]] = [
    ("open", re.compile(r"^OPEN (?P<side>buy|sell) (?P<vol>[\d.]+) (?P<sym>\S+) .*?magic=(?P<magic>\d+) comment=(?P<comment>\S+) -> ticket=(?P<ticket>\S+)")),
    ("mother_open", re.compile(r"^MOTHER (?P<eng>\S+) (?P<side>buy|sell) vol=(?P<vol>[\d.]+) entry=(?P<entry>[\d.]+) stop=(?P<stop>[\d.]+) risk=\$(?P<risk>[\d.]+) ticket=(?P<ticket>\S+)")),
    ("skipped", re.compile(r"^MOTHER (?P<eng>\S+) (?P<side>buy|sell) entry=(?P<entry>[\d.]+) SKIPPED \((?P<why>[^)]*)\)")),
    ("mother_closed", re.compile(r"^MOTHER CLOSED (?P<eng>\S+) net_after_cost=(?P<net>[-+\d.]+)")),
    ("shadow_closed", re.compile(r"^SHADOW MOTHER CLOSED (?P<eng>\S+) net_after_cost=(?P<net>[-+\d.]+)")),
    ("child_stop", re.compile(r"^CHILD \S+ candle \d+: R=.*sequential stop")),
    ("child_open", re.compile(r"^CHILD (?P<eng>\S+) candle (?P<candle>\d+) (?P<mult>[\d.]+)x vol=")),
    ("child_skip", re.compile(r"^CHILD ")),
    ("flatten", re.compile(r"^flatten \((?P<why>[^)]*)\) ticket=(?P<ticket>\S+) -> (?P<resp>.*)$")),
    ("own_found", re.compile(r"^startup: own position found ticket=(?P<ticket>\S+)")),
    ("adopted", re.compile(r"^ADOPTED own position ticket=(?P<ticket>\S+) magic=(?P<magic>\d+)")),
    ("close", re.compile(r"^CLOSE ticket=(?P<ticket>\S+) \((?P<why>[^)]*)\)")),
    ("close_error", re.compile(r"^WARN close ticket=(?P<ticket>\S+)")),
    ("safety", re.compile(r"^SAFETY")),
    ("note", re.compile(r"^NOTE:")),
    ("trail", re.compile(r"^TRAIL ")),
    ("start", re.compile(r"^LIVE on ")),
    ("stop", re.compile(r"^STOP")),
    ("loop_error", re.compile(r"^WARN loop error")),
    ("error", re.compile(r"ERROR")),
]
KIND_LABEL = {
    "open": "ورود (سفارش)",
    "mother_open": "مادر باز شد",
    "skipped": "مادر رد شد (ساعت بد)",
    "mother_closed": "مادر بسته شد",
    "shadow_closed": "مادر shadow بسته شد",
    "child_open": "فرزند وارد شد",
    "child_stop": "توقف توالی فرزندها",
    "child_skip": "فرزند",
    "close": "درخواست بستن",
    "adopted": "پوزیشن یتیم به مدیریت گرفته شد",
    "flatten": "بستن پوزیشن (flatten)",
    "own_found": "پوزیشن موجود هنگام شروع (فقط گزارش)",
    "close_error": "خطای بستن",
    "safety": "اقدام ایمنی (orphan)",
    "note": "یادداشت",
    "trail": "تریل",
    "start": "شروع موتور",
    "stop": "توقف",
    "loop_error": "خطای حلقه (اتصال)",
    "error": "خطا",
}


def _parse_ts(raw: str) -> datetime | None:
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def parse_log_lines(lines, symbol: str) -> list[dict[str, Any]]:
    """Turn raw trader.log lines of one engine into classified events."""
    events: list[dict[str, Any]] = []
    for raw in lines:
        m = LINE_RE.match(raw.rstrip("\n"))
        if not m:
            continue
        ts = _parse_ts(m.group("ts"))
        if ts is None:
            continue
        msg = m.group("msg")
        kind, groups = None, {}
        for k, rx in RULES:
            mm = rx.search(msg)
            if mm:
                kind, groups = k, mm.groupdict()
                break
        if kind is None:
            continue
        ev = {
            "ts_utc": ts.strftime("%Y-%m-%d %H:%M:%S"),
            "tehran": ts.astimezone(TEHRAN).strftime("%Y-%m-%d %H:%M:%S"),
            # The engine clock is UTC; the broker-server column is filled in
            # build_ledger once the offset has been measured from the EA.
            "srv": None,
            "day": ts.strftime("%Y-%m-%d"),
            "epoch": ts.timestamp(),
            "symbol": symbol,
            "kind": kind,
            "label": KIND_LABEL.get(kind, kind),
            "ticket": None,
            "side": groups.get("side"),
            "volume": groups.get("vol"),
            "entry": groups.get("entry"),
            "risk_usd": groups.get("risk"),
            "net_usd": None,
            "detail": msg,
        }
        if groups.get("ticket") not in (None, "None", "-1"):
            ev["ticket"] = groups.get("ticket")
        if groups.get("net") is not None:
            ev["net_usd"] = float(groups["net"])
        if kind == "open":
            continue  # the MOTHER line carries the same ticket; avoid duplicate rows
        events.append(ev)
    return events


def _link_mothers(events: list[dict[str, Any]]) -> None:
    """Attach a MOTHER CLOSED result to the mother opened before it (per symbol)."""
    open_mother = None
    for ev in events:
        if ev["kind"] in ("mother_open", "skipped"):
            open_mother = ev if ev["kind"] == "mother_open" else None
            ev["status"] = "SKIPPED (ساعت بد)" if ev["kind"] == "skipped" else "باز"
        elif ev["kind"] in ("mother_closed", "shadow_closed") and open_mother is not None:
            open_mother["status"] = "بسته شد" if ev["kind"] == "mother_closed" else "shadow بسته شد"
            open_mother["net_usd"] = ev["net_usd"]
            # The close timestamp is what a P/L curve and an Entry->Exit report
            # need; without it the mother row only said "closed" with no time.
            open_mother["closed_epoch"] = ev.get("epoch")
            ev["ticket"] = open_mother["ticket"]
            open_mother = None
        elif ev["kind"] == "close" and open_mother is not None and ev["ticket"] == open_mother["ticket"]:
            open_mother["status"] = "درخواست بستن ثبت شد"
        elif ev["kind"] == "close_error" and open_mother is not None:
            # A refused close request is not proof that the position is still
            # open: MT5 may have executed the first request (2026-12-11:
            # 413942829/830 were closed, the second request was refused).
            # build_ledger() upgrades this to "closed (MT5)" when the exit
            # deal exists.
            open_mother["status"] = "درخواست بستن رد شد (بررسی MT5 لازم است)"
        elif ev["kind"] == "flatten" and open_mother is not None and ev["ticket"] == open_mother["ticket"]:
            # resp is the EA's answer dict as text; retcode 10009 = executed.
            ok = "'retcode': 10009" in str(ev.get("detail", ""))
            open_mother["status"] = "بسته شد (flatten)" if ok else "flatten ناموفق"
            open_mother["net_usd"] = None  # net is in MT5 history; not in the log
            ev["note"] = "startup flatten (see MT5 deal)"
            open_mother = None


def _engine_log_files(base: Path, dirname: str) -> list[Path]:
    """``trader.log`` plus the rotated ``trader-<stamp>.log`` files, oldest first.

    Every engine start renames the old ``trader.log`` to ``trader-<stamp>.log``
    (``_archive_previous_run``). Reading only ``trader.log`` loses a mother that
    was opened before the restart and closed after it: its ``MOTHER CLOSED``
    line has no open to link to, so ``net_usd`` stays ``None`` and the trade
    disappears from the P/L curve and the board (2026-12-17: ETH's 15:01 mother
    closed at 00:34 after the 17:16 restart -> the Studio said "0 trades, $0.00"
    while MT5 had closed three deals for -131.78).
    """
    d = base / dirname
    if not d.is_dir():
        return []
    files = sorted(d.glob("trader-*.log"))
    current = d / "trader.log"
    if current.exists():
        files.append(current)
    return files


# Parsed-and-linked events per (base dir, engine dir), invalidated by the
# files' mtime/size. The board reads this on every 2 s poll; re-parsing days of
# log on each poll is wasted work, and a stale cache would hide a new close.
_LOG_CACHE: dict[tuple[str, str], tuple[tuple, list]] = {}


def _engine_events(base: Path, dirname: str, symbol: str) -> list[dict[str, Any]]:
    files = _engine_log_files(base, dirname)
    sig = tuple((p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in files)
    key = (str(base), dirname)
    hit = _LOG_CACHE.get(key)
    if hit is not None and hit[0] == sig:
        return [dict(e) for e in hit[1]]
    evs: list[dict[str, Any]] = []
    for path in files:
        with path.open(encoding="utf-8", errors="replace") as fh:
            evs.extend(parse_log_lines(fh, symbol))
    evs.sort(key=lambda e: e["epoch"])
    _link_mothers(evs)
    _LOG_CACHE[key] = (sig, [dict(e) for e in evs])
    return [dict(e) for e in evs]


def read_log_events(root: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    base = root / "champions-offline"
    for dirname, symbol in ENGINE_DIRS.items():
        events.extend(_engine_events(base, dirname, symbol))
    events.sort(key=lambda e: e["epoch"])
    return events


# Short memory of EA failures: a dead EA (MT5 closed, EA detached) used to cost
# every caller its own 8-second wait, so one HTTP page fanned out into a minute
# of blocked reads. One failure now fails the next callers fast and briefly.
_BRIDGE_DOWN_UNTIL: float = 0.0
_BRIDGE_LAST_ERROR: str = ""
BRIDGE_DOWN_COOLDOWN = 3.0


def _bridge_down_note() -> str:
    return _BRIDGE_LAST_ERROR or "the EA is not answering"


def _bridge_heartbeat_fresh(files_dir: str, stale_after: float = 10.0) -> bool | None:
    """True/False from status.json's age, None when there is no status at all."""
    try:
        from trade_mcp import broker_clock as bc
        age = bc.heartbeat_age(files_dir)
    except Exception:                                     # noqa: BLE001
        return None
    if age is None:
        return None
    return age <= stale_after


def _bridge_request(files_dir: str, cmd: str, timeout: float, **params: Any) -> Any:
    """Minimal client for the TradeMCPFile EA file bridge (same protocol as
    champions_live_trader.FileMT5). Kept local on purpose: importing the live
    trader module would change sys.path of the Studio process."""
    import json
    import os
    import time
    import uuid

    global _BRIDGE_DOWN_UNTIL, _BRIDGE_LAST_ERROR

    root = Path(files_dir).expanduser() / "trade-mcp"
    inbox, outbox = root / "in", root / "out"
    if not outbox.is_dir():
        raise RuntimeError(f"bridge folder not found: {outbox}")

    # 1) a stale heartbeat means the EA is gone (MT5 restarting): do not spend
    #    the whole timeout writing requests nobody will answer.
    fresh = _bridge_heartbeat_fresh(files_dir)
    if fresh is False:
        _BRIDGE_DOWN_UNTIL = time.monotonic() + BRIDGE_DOWN_COOLDOWN
        _BRIDGE_LAST_ERROR = ("no fresh EA heartbeat (MT5 closed or the EA is "
                              "detached) -> waiting for it, no orders")
        raise RuntimeError(_BRIDGE_LAST_ERROR)
    # 2) recent failure: fail fast, do not queue one wait per caller.
    if time.monotonic() < _BRIDGE_DOWN_UNTIL:
        raise RuntimeError(_bridge_down_note())
    inbox.mkdir(parents=True, exist_ok=True)
    req_id = uuid.uuid4().hex[:12]
    req_path = inbox / f"{req_id}.json"
    res_path = outbox / f"{req_id}.json"
    tmp = req_path.with_name(req_path.name + ".tmp")
    tmp.write_text(json.dumps({"id": req_id, "cmd": cmd, "params": params}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, req_path)
    deadline = time.monotonic() + timeout
    data = None
    while time.monotonic() < deadline:
        try:
            text = res_path.read_text(encoding="utf-8-sig", errors="replace").strip()
        except OSError:
            text = ""
        if text:
            try:
                data = json.loads(text)
                break
            except json.JSONDecodeError:
                pass  # EA may still be writing
        time.sleep(0.05)
    for pth in (req_path, res_path):
        try:
            pth.unlink()
        except OSError:
            pass
    if data is None:
        _BRIDGE_DOWN_UNTIL = time.monotonic() + BRIDGE_DOWN_COOLDOWN
        _BRIDGE_LAST_ERROR = (f"no answer from the EA for '{cmd}' within "
                              f"{timeout:.0f}s (is TradeMCPFile attached with algo "
                              f"trading on?)")
        raise RuntimeError(_BRIDGE_LAST_ERROR)
    _BRIDGE_DOWN_UNTIL = 0.0
    _BRIDGE_LAST_ERROR = ""
    if not data.get("ok", False):
        err = data.get("error") or {}
        raise RuntimeError(f"EA error on '{cmd}': {err.get('message') if isinstance(err, dict) else err}")
    return data.get("data")


_MT5_DEALS_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def champion_closed_deals(root: Path, files_dir: str, *, ttl: float = 30.0,
                          timeout: float = 8.0, max_days: float = 90.0) -> dict[str, Any]:
    """Champion-magic deal history for the board's closed P/L, cached.

    The engine log records only the mother's net in ``MOTHER CLOSED``; the
    children are separate broker positions whose realized profit exists only in
    the deal history. A board that reads the log alone understates the account
    (2026-12-17: ETH's mother was -23.22 while the broker had closed three
    positions for -131.78). The broker is the authority, so the board asks it
    whenever the EA answers, and falls back to the log when it does not.
    """
    now = datetime.now(timezone.utc).timestamp()
    try:
        first = min((e["epoch"] for e in read_log_events(root)), default=now - 7 * 86400)
    except Exception:                                            # noqa: BLE001
        first = now - 7 * 86400
    first = max(float(first), now - max_days * 86400)
    bucket = int(now // max(1.0, ttl))
    key = f"{files_dir}|{int(first)}|{bucket}"
    hit = _MT5_DEALS_CACHE.get(key)
    if hit is not None and time.monotonic() - hit[0] < ttl:
        return hit[1]
    out = fetch_mt5_deals(files_dir, first, now, timeout=timeout)
    _MT5_DEALS_CACHE[key] = (time.monotonic(), out)
    return out


def champion_closed_roundtrips(root: Path, *, ttl: float = 30.0,
                               timeout: float = 8.0) -> dict[str, Any]:
    """Closed champion round-trips, one row per closed broker position.

    The engine log's ``MOTHER CLOSED`` carries only the mother's net; each child
    is a separate broker position whose realized cash exists only in the deal
    history. The broker is the authority, so this reads its deals (cached) and
    falls back to ``champion_trades`` when the EA cannot be asked. Deal times
    are broker-server epochs, so they are shifted by the measured offset to UTC
    before they sit next to the engine's own UTC rows.

    A broker-history problem must never erase the engine's own record: the
    fallback keeps the curve/buckets honest, and the reason is printed so the
    Studio log says what happened instead of the page silently showing zero.
    """
    from trade_mcp import broker_clock as bc

    try:
        files_dir = bc.resolve_files_dir(root) or ""
    except Exception:                                            # noqa: BLE001
        files_dir = ""
    if not files_dir:
        fallback = champion_trades(root, "ALL", use_mt5=False)
        return {**fallback, "source": "engine_log"}
    try:
        return _roundtrips_from_deals(root, files_dir, ttl=ttl, timeout=timeout)
    except Exception as exc:                                     # noqa: BLE001
        print(f"[STUDIO] champion_closed_roundtrips: broker deals unavailable "
              f"({type(exc).__name__}: {exc}) -> engine log", flush=True)
        fallback = champion_trades(root, "ALL", use_mt5=False)
        return {**fallback, "source": "engine_log"}


def _roundtrips_from_deals(root: Path, files_dir: str, *, ttl: float,
                           timeout: float) -> dict[str, Any]:
    from trade_mcp import broker_clock as bc

    try:
        offset, _src = bc.read_server_offset(files_dir)
    except Exception:                                            # noqa: BLE001
        offset = None
    deals = champion_closed_deals(root, files_dir, ttl=ttl, timeout=timeout)
    rows: list[dict[str, Any]] = []
    if deals.get("ok"):
        by_pos: dict[str, dict[str, Any]] = {}
        for d in deals.get("deals") or []:
            pos = str(d.get("position_id") or "")
            if not pos:
                continue
            slot = by_pos.setdefault(pos, {"in": None, "out": [], "symbol": d.get("symbol")})
            if d.get("entry") == "in":
                if slot["in"] is None:
                    slot["in"] = d
            elif d.get("entry") == "out":
                slot["out"].append(d)
        for pos, slot in by_pos.items():
            if not slot["out"]:
                continue
            ent, ext = slot["in"], slot["out"][0]
            ref = ent or ext
            net = round(sum(float(x.get("net_usd") or 0.0) for x in slot["out"])
                        + (float(ent.get("net_usd") or 0.0) if ent else 0.0), 2)
            open_ts = (float(ent["epoch"]) - offset) if (ent and offset is not None) \
                else (float(ent["epoch"]) if ent else 0.0)
            close_ts = (float(ext["epoch"]) - offset) if offset is not None \
                else float(ext["epoch"])
            rows.append({
                "symbol": slot["symbol"], "ticket": pos,
                "side": str(ref.get("side") or "").upper(),
                "volume": _safe_float_local(ref.get("volume")),
                "entry": _safe_float_local(ent.get("price")) if ent else None,
                "exit": _safe_float_local(ext.get("price")),
                "open_ts": open_ts, "close_ts": close_ts,
                "pnl_usd": net, "venue": "MT5 DEMO", "source": "mt5",
                "engine": "champion", "status": "بسته شد",
            })
    if rows:
        rows.sort(key=lambda r: (r["open_ts"], r["ticket"] or ""))
        return {"ok": True, "symbol": "ALL", "trades": rows, "count": len(rows),
                "use_mt5": True, "source": "mt5"}
    fallback = champion_trades(root, "ALL", use_mt5=False)
    return {**fallback, "source": "engine_log"}


def fetch_mt5_deals(files_dir: str, day_start: float, day_end: float, timeout: float = 8.0) -> dict[str, Any]:
    """Champion-magic deals from MT5 history for a window (epoch seconds, UTC).

    The window is widened by 6 h on both sides because MT5 deal times are in
    broker server time (UTC+2/+3) and the day boundary must not cut a deal.
    """
    try:
        raw = _bridge_request(files_dir, "history_deals", timeout,
                              date_from=int(day_start - 6 * 3600),
                              date_to=int(day_end + 6 * 3600))
    except Exception as e:  # noqa: BLE001 - surface any bridge failure to the UI
        return {"ok": False, "error": f"{type(e).__name__}: {e}", "deals": []}
    deals = []
    for d in raw if isinstance(raw, list) else []:
        magic = int(d.get("magic") or 0)
        if magic not in CHAMPION_MAGICS:
            continue
        # DEAL_TIME is the *broker server* epoch. Reading it as UTC (what
        # this did until now) shifted every deal by the server offset (+2/+3 h
        # on Alpari), which is exactly the "wrong hour" that showed up next to
        # the Tehran rows. Keep the raw epoch here; build_ledger() fills
        # srv_time with the measured offset.
        srv = datetime.fromtimestamp(int(d.get("time") or 0), tz=timezone.utc)
        net = float(d.get("profit") or 0) + float(d.get("swap") or 0) + float(d.get("commission") or 0)
        deals.append({
            "ticket": d.get("ticket"), "position_id": d.get("position_id"),
            "order_id": d.get("order_id"), "symbol": d.get("symbol"),
            "magic": magic, "side": d.get("type"), "entry": d.get("entry"),
            "volume": d.get("volume"), "price": d.get("price"),
            "profit": d.get("profit"), "swap": d.get("swap"),
            "commission": d.get("commission"), "net_usd": round(net, 2),
            "srv_time": srv.strftime("%Y-%m-%d %H:%M:%S"), "srv_day": srv.strftime("%Y-%m-%d"),
            "epoch": int(d.get("time") or 0),
            "comment": d.get("comment"),
        })
    return {"ok": True, "error": None, "deals": deals}


def loop_error_kind(msg: str) -> str:
    """``WARN loop error: KeyError: 'entry_bar'`` -> ``KeyError: 'entry_bar'``.

    The collapse used to stamp every merged window "bridge timeouts (EA not
    answering)". On 2026-12-15 that relabelled 1 100 ``KeyError: 'entry_bar'``
    lines as bridge timeouts for 18 h, so the real cause (an adopted position
    missing two keys) stayed invisible while the operator was told the EA was
    not answering. Keep the actual error text.
    """
    text = str(msg or "").strip()
    for prefix in ("WARN loop error", "WARN positions() failed"):
        if text.startswith(prefix):
            text = text[len(prefix):].lstrip(": ").strip()
            break
    return text or "loop error"


def is_bridge_timeout(msg: str) -> bool:
    """True only when the text really is a bridge/answer problem."""
    k = str(msg or "").lower()
    return ("no answer for" in k or "bridgeerror" in k or "timeout" in k
            or "ea not answering" in k or "ea still" in k)


def collapse_loop_errors(events: list[dict[str, Any]], gap_seconds: float = 120.0) -> list[dict[str, Any]]:
    """Merge consecutive bridge timeouts into one row per outage window.

    2026-12-11: a dropped EA produced ~1 000 identical ``WARN loop error``
    lines (one per poll). They are connectivity noise, not trades, and they
    pushed the real rows out of every table and log view. A window ends when
    the gap to the next error is larger than ``gap_seconds`` or the symbol
    changes; the merged row keeps the first/last time and the count.
    """
    out: list[dict[str, Any]] = []
    for ev in events:
        if ev.get("kind") != "loop_error":
            out.append(ev)
            continue
        prev = out[-1] if out else None
        same_window = (
            prev is not None
            and prev.get("kind") == "loop_error"
            and prev.get("symbol") == ev.get("symbol")
            and float(ev.get("epoch") or 0) - float(prev.get("epoch_last") or prev.get("epoch") or 0)
            <= gap_seconds
        )
        if same_window:
            prev["errors"] = int(prev.get("errors") or 1) + 1
            prev["epoch_last"] = ev.get("epoch")
            prev["ts_utc_last"] = ev.get("ts_utc")
            prev["tehran_last"] = ev.get("tehran")
            _kind = loop_error_kind(prev.get("detail") or "")
            _what = ("bridge timeouts (EA not answering)" if is_bridge_timeout(_kind)
                     else f"loop errors (first: {_kind})")
            prev["detail"] = f"{prev.get('errors')} {_what}"
            continue
        merged = dict(ev)
        merged["errors"] = 1
        merged["epoch_last"] = ev.get("epoch")
        merged["ts_utc_last"] = ev.get("ts_utc")
        merged["tehran_last"] = ev.get("tehran")
        out.append(merged)
    return out


TEHRAN_TZ = ZoneInfo("Asia/Tehran")
REFERENCE_SESSIONS = (("London", "Europe/London", 8), ("NewYork", "America/New_York", 8))


def session_bucket(ts_utc, tz_name: str, open_hour: int = 8) -> int:
    """Hours since the reference session opened (same rule as the live trader)."""
    if ts_utc is None:
        return 0
    ts = ts_utc.timestamp() if hasattr(ts_utc, "timestamp") else float(ts_utc)
    tz = ZoneInfo(tz_name)
    local = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(tz)
    open_dt = datetime(local.year, local.month, local.day, open_hour, 0, tzinfo=tz)
    return int(math.floor((ts - open_dt.timestamp()) / 3600.0))


def audit_log_lines(lines: list[str], symbol: str, *, day: str = "",
                    shifts_hours=(0,)) -> dict[str, Any]:
    """Answer "why was that trade only a shadow?" from a raw trader.log tail.

    For every mother in the window: did it become a real order, and if not,
    which filter refused it — with the session bucket in UTC, Tehran and local
    time so a wrong clock is visible instead of guessed. ``shifts_hours``
    re-runs the bad-hour test on artificially shifted log times (a shifted
    result means the decision depends on the clock, not on the strategy).
    """
    events = parse_log_lines(lines, symbol)
    shadow = []
    for i, ev in enumerate(events):
        if ev.get("kind") == "skipped":
            nxt = events[i + 1] if i + 1 < len(events) else {}
            detail = ev.get("detail") or ""
            why = "bad hour"
            for sname, tz_name, h in REFERENCE_SESSIONS:
                if f"bad-hour {sname}" in detail:
                    why = f"bad-hour {sname}"
            if "chain cooldown" in detail:
                why = "chain cooldown (3 losses)"
            if "spread" in detail:
                why = "spread too wide"
            shadow.append({**ev, "why": why, "bucket": {
                sname: session_bucket(ev.get("epoch"), tz_name, h)
                for sname, tz_name, h in REFERENCE_SESSIONS}})
        elif ev.get("kind") == "mother_open" and not ev.get("ticket"):
            shadow.append({**ev, "why": "order not placed (empty ticket)",
                           "bucket": {sname: session_bucket(ev.get("epoch"), tz, h)
                                      for sname, tz, h in REFERENCE_SESSIONS}})
    moved = []
    if shifts_hours:
        for shift in shifts_hours:
            for row in shadow:
                ts = (row.get("epoch") or 0) + shift * 3600
                if row.get("why", "").startswith("bad-hour"):
                    session_name = row["why"].split()[-1]
                    tz_name, open_h = next(((tz, h) for n, tz, h in REFERENCE_SESSIONS
                                            if n == session_name), ("UTC", 8))
                    moved.append({"ts_utc": row.get("ts_utc"), "why": row["why"],
                                  "shift_h": shift,
                                  "bucket_after_shift": session_bucket(ts, tz_name, open_h)})
    return {"symbol": symbol, "day": day, "events": len(events),
            "all_events": events,
            "shadows": shadow, "shift_test": moved, "lines": len(lines)}


def condense_loop_errors(lines: list[str], gap_seconds: float = 120.0) -> list[str]:
    """Same collapse as :func:`collapse_loop_errors`, but on the raw text.

    The Studio raw-log box shows the file itself, so it has to be cleaned the
    same way the tables are: a dropped EA writes one ``WARN loop error`` per
    poll (thousands a day). Each outage window of two or more lines becomes one
    ``NOTE`` line that keeps the count and the first/last timestamp; a single
    noisy line and every other line are kept verbatim, in the original order.
    """
    out: list[str] = []
    window: list[tuple[str, datetime]] = []

    def flush() -> None:
        if not window:
            return
        if len(window) == 1:
            out.append(window[0][0])
        else:
            first, last = window[0][1], window[-1][1]
            fmt = "%Y-%m-%dT%H:%M:%SZ"
            span = first.strftime(fmt) if first == last else f"{first.strftime(fmt)} .. {last.strftime(fmt)}"
            kind = loop_error_kind(window[0][0])
            what = ("bridge timeouts / positions() failures (EA not answering)"
                    if is_bridge_timeout(kind) else f"loop errors (first: {kind})")
            out.append(f"[{span}] NOTE: {len(window)} {what} in this window — collapsed")
        window.clear()

    for raw in lines:
        m = LINE_RE.match(raw.rstrip("\n"))
        ts = _parse_ts(m.group("ts")) if m else None
        # Connection noise comes in two shapes from the engine: the loop error
        # and the positions() timeout (same cause, one per poll). Both are
        # collapsed; anything else is a real event and stays verbatim.
        noisy = bool(m and ts is not None and (
            m.group("msg").startswith("WARN loop error")
            or m.group("msg").startswith("WARN positions() failed")))
        if not noisy:
            flush()
            out.append(raw)
            continue
        if window and (ts - window[-1][1]).total_seconds() > gap_seconds:
            flush()
        window.append((raw, ts))
    flush()
    return out


def _apply_server_clock(rows: list[dict[str, Any]], offset: int | None) -> None:
    """Fill the ``srv`` column of events and deals with the measured offset."""
    label = offset_label(offset)
    for row in rows:
        epoch = row.get("epoch")
        row["srv_offset"] = offset
        row["srv_label"] = label
        if offset is None or epoch is None:
            if "srv" not in row:
                row["srv"] = None
            continue
        srv = datetime.fromtimestamp(float(epoch) + int(offset), tz=timezone.utc)
        row["srv"] = srv.strftime("%Y-%m-%d %H:%M:%S")


def build_ledger(root: Path, day: str = "", symbol: str = "ALL",
                 use_mt5: bool = True, files_dir: str = "") -> dict[str, Any]:
    events = read_log_events(root)
    if symbol and symbol != "ALL":
        events = [e for e in events if e["symbol"] == symbol]
    days = sorted({e["day"] for e in events})

    # The EA is the only trustworthy source for the broker clock: measure it
    # once per build (cheap, 3 s cap) so no view has to assume an offset.
    ea: dict[str, Any] = {}
    offset: int | None = None
    if files_dir:
        try:
            ea = probe_ea(files_dir, ping_timeout=3.0)
            offset = ea.get("server_offset_seconds")
        except Exception:  # noqa: BLE001 - the ledger must render without the EA
            ea, offset = {}, None
    events = collapse_loop_errors(events)
    _apply_server_clock(events, offset)

    mt5: dict[str, Any] = {"ok": False, "error": "MT5 not requested", "deals": []}
    if use_mt5 and files_dir:
        # Pull a wider window so every day listed in the logs can be shown.
        # Always ask MT5 (also for a symbol with no log lines yet). Without
        # log lines the window falls back to the last 7 days.
        end = datetime.now(timezone.utc).timestamp()
        first = min((e["epoch"] for e in events), default=end - 7 * 86400)
        mt5 = fetch_mt5_deals(files_dir, first, end)
        if mt5["ok"]:
            days = sorted(set(days) | {d["srv_day"] for d in mt5["deals"]})
    elif use_mt5:
        mt5 = {"ok": False, "error": "no MT5 MQL5/Files directory found (set TRADE_MCP_FILES_DIR)", "deals": []}

    if not day or day == "latest":
        day = days[-1] if days else ""
    day_events = [e for e in events if e["day"] == day]
    # MT5 deals are fetched for all champion magics; keep only this symbol's deals
    # (otherwise every engine's view shows the BTC deals, as seen 2026-12-11).
    day_mt5 = [d for d in mt5["deals"] if d["srv_day"] == day
               and (not symbol or symbol == "ALL" or d.get("symbol") == symbol)]
    # Deals carry the server epoch already; give them the same labelled clock.
    _apply_server_clock(day_mt5, offset)

    # A "close error" in the log is not a real failure when MT5 has an exit
    # deal for that position (2026-12-11: the 829/830 closes were executed,
    # the second request was refused as a duplicate). Mark those as confirmed
    # AND fix the mother row: it used to keep saying "open" while the trade
    # was closed with a real P/L.
    # MT5 day = broker-server day, the engine day = UTC day. After 21:00 UTC
    # the two disagree on a +3 h server, so the exit deal may sit one srv day
    # later. Match exits across every fetched deal, not only this day's.
    exits_by_pos = {str(d.get("position_id")) for d in mt5["deals"] if d.get("entry") == "out"}
    net_by_pos: dict[str, float] = {}
    for d in mt5["deals"]:
        if d.get("entry") == "out":
            pos = str(d.get("position_id"))
            net_by_pos[pos] = round(net_by_pos.get(pos, 0.0) + float(d.get("net_usd") or 0.0), 2)
    for e in day_events:
        if e["kind"] != "close_error":
            continue
        e["mt5_confirmed"] = str(e.get("ticket")) in exits_by_pos
        if e["mt5_confirmed"]:
            e["label"] = "خطای ظاهری: MT5 بستن را تأیید کرد"
    for e in day_events:
        if e["kind"] != "mother_open":
            continue
        ticket = str(e.get("ticket"))
        if ticket in exits_by_pos and e.get("status") not in ("بسته شد", "بسته شد (flatten)"):
            e["status"] = "بسته شد (تأیید MT5)"
            e["net_usd"] = net_by_pos.get(ticket)
            e["closed_by"] = "MT5 deal history"
    summary = {
        "mothers_opened": sum(1 for e in day_events if e["kind"] == "mother_open"),
        "mothers_skipped": sum(1 for e in day_events if e["kind"] == "skipped"),
        "children_opened": sum(1 for e in day_events if e["kind"] == "child_open"),
        "safety_actions": sum(1 for e in day_events if e["kind"] == "safety"),
        "close_errors": sum(1 for e in day_events if e["kind"] == "close_error" and not e.get("mt5_confirmed")),
        "close_errors_confirmed_by_mt5": sum(1 for e in day_events if e["kind"] == "close_error" and e.get("mt5_confirmed")),
        "bridge_outages": sum(1 for e in day_events if e["kind"] == "loop_error"),
        "bridge_errors": sum(int(e.get("errors") or 1) for e in day_events if e["kind"] == "loop_error"),
        "mt5_deals": len(day_mt5),
        "mt5_net_usd": round(sum(d["net_usd"] for d in day_mt5), 2),
    }
    return {
        "ok": True,
        "day": day,
        "days": days,
        "symbol": symbol,
        "summary": summary,
        "events": day_events,
        "mt5": {"ok": mt5["ok"], "error": mt5.get("error"), "deals": day_mt5,
                "server_offset_label": offset_label(offset)},
        "ea": {
            "connected": bool(ea.get("ea_connected")),
            "version": ea.get("ea_version"),
            "heartbeat_age_seconds": ea.get("heartbeat_age_seconds"),
            "server_offset_seconds": offset,
            "server_offset_label": offset_label(offset),
            "reason": ea.get("reason") or "",
        },
        "note": ("ساعت‌ها: log = UTC، tehran = UTC+3:30، srv = ساعت سرور بروکر با آفست "
                 "اندازه‌گیری‌شده از ping. خطاهای اتصال در یک پنجره ادغام شده‌اند."),
    }


def champion_trades(root: Path, symbol: str = "ALL", *,
                    use_mt5: bool = True, files_dir: str = "") -> dict[str, Any]:
    """Closed champion round-trips (Entry -> Exit) from the engines' own records.

    Two sources, both read from disk (never invented):

    * ``trader.log`` — the engine's own ``MOTHER ...`` open and
      ``MOTHER CLOSED``/``SHADOW MOTHER CLOSED`` lines, linked per engine. This
      is the strategy's net after costs.
    * MT5 deal history — the broker's cash for the same champion magics. Used
      to confirm the exit and to give the row the broker's own time/price.

    The P/L curve and the Entry->Exit trade report read this instead of the
    V5 paper journals, so the Studio shows the account that is actually
    trading (the four champion symbols on the demo account).
    """
    want = (symbol or "ALL").strip().upper()
    rows: list[dict[str, Any]] = []
    try:
        events = read_log_events(root)
    except Exception:                                            # noqa: BLE001
        events = []
    for ev in events:
        if want != "ALL" and str(ev.get("symbol") or "").upper() != want:
            continue
        if ev.get("kind") != "mother_open":
            continue
        if ev.get("net_usd") is None:
            continue
        if str(ev.get("status") or "").startswith("باز"):
            continue
        open_ts = float(ev.get("epoch") or 0.0)
        close_ts = float(ev.get("closed_epoch") or 0.0)
        rows.append({
            "symbol": ev.get("symbol"),
            "ticket": ev.get("ticket"),
            "side": str(ev.get("side") or "").upper(),
            "volume": _safe_float_local(ev.get("volume")),
            "entry": _safe_float_local(ev.get("entry")),
            "exit": None,
            "open_ts": open_ts,
            "close_ts": close_ts,
            "pnl_usd": float(ev.get("net_usd") or 0.0),
            "venue": "MT5 DEMO",
            "source": "engine_log",
            "engine": "champion",
            "status": ev.get("status"),
        })
    # MT5 confirms the exit and carries the broker's own price/time. Match by
    # position_id (the ticket) so a log row gets the real exit price; the log
    # alone does not record it.
    if use_mt5 and files_dir:
        end = datetime.now(timezone.utc).timestamp()
        first = min((r["open_ts"] for r in rows), default=end - 7 * 86400)
        mt5 = fetch_mt5_deals(files_dir, first, end)
        exits: dict[str, dict[str, Any]] = {}
        for d in mt5.get("deals") or []:
            if d.get("entry") != "out":
                continue
            pos = str(d.get("position_id"))
            if pos and pos not in exits:
                exits[pos] = d
        for r in rows:
            d = exits.get(str(r.get("ticket")))
            if not d:
                continue
            r["exit"] = _safe_float_local(d.get("price"))
            if not r["close_ts"]:
                r["close_ts"] = float(d.get("epoch") or 0.0)
            r["source"] = "engine_log+mt5"
    rows.sort(key=lambda r: (r["open_ts"], r["ticket"] or ""))
    return {"ok": True, "symbol": symbol, "trades": rows,
            "count": len(rows), "use_mt5": bool(use_mt5 and files_dir)}


def _safe_float_local(val: Any) -> float:
    try:
        x = float(val)
        return x if (x == x and abs(x) != float("inf")) else 0.0
    except (TypeError, ValueError):
        return 0.0
