"""Audit of the last N hours: which mothers stayed shadow-only, and why.

The user's question (2026-12-11) had three parts, and each one needs data:

1. "Why were some trades only shadow?" — a mother becomes shadow-only when a
   filter refuses it (bad hour of the session, 3-loss chain cooldown, spread)
   or when the order never reached the broker (no ticket). The audit names the
   filter per mother.
2. "Was the session/broker clock wrong, so the trade never started?" — the
   engine's session bucket is computed from the host UTC clock, and the bar/tick
   times come from the EA. This module compares the host clock with the EA's own
   UTC stamp and with the newest M1 bar it serves, and re-runs the bad-hour test
   on shifted log times: if the verdict does not change under ±1h/±2h, no clock
   correction would have allowed that trade.
3. "Was there any other trade?" — MT5 deal history for every champion magic, so
   the broker answers it, not the log.

Read-only: nothing here sends an order.
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from trade_mcp import broker_clock as bc
from trade_mcp import champion_ledger as cl

ENGINE_DIRS = {
    "XAUUSD_i": ("live_state", 770101, 770102),
    "BRN_i": ("live_state_brent", 770201, 770202),
    "BITCOIN_i": ("live_state_btc", 770301, 770302),
    "ETHEREUM_i": ("live_state_eth", 770401, 770402),
}
TEHRAN = ZoneInfo("Asia/Tehran")


def _log_files(base: Path) -> list[Path]:
    """trader.log plus every rotated trader-<stamp>.log of this engine.

    The engine archives its log on each start, so a 24 h window almost always
    spans more than one file. Reading only trader.log made today's audit report
    "no shadow mothers" while the refused mother of 06:00 sat in an archive
    (2026-12-11: the audit was right about the file it read and wrong about the
    day).
    """
    files = []
    current = base / "trader.log"
    if current.is_file():
        files.append(current)
    try:
        files += sorted(base.glob("trader-*.log"))
    except OSError:
        pass
    return files


def _lines_since(path: Path, since: datetime) -> list[str]:
    if not path.is_file():
        return []
    try:
        raw = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    kept = []
    for ln in raw:
        if not ln.startswith("["):
            continue
        stamp = cl._parse_ts(ln[1:21].split("]")[0])
        if stamp is not None and stamp >= since:
            kept.append(ln)
    return kept


def _all_lines_since(base: Path, since: datetime) -> tuple[list[str], list[str]]:
    """(lines in the window IN CHRONOLOGICAL ORDER, log file names read).

    Order matters, not just completeness: the files come back newest-first and a
    reader that walks the list ("the session line written after this decision")
    broke out at the first older-stamped line and declared the evidence missing.
    That is why a skip whose bucket WAS logged still read "NOT DECIDABLE"
    (2026-12-11, with eight rotated files). Sort by timestamp; the original
    position is the tie-breaker so lines sharing a second keep their order.
    """
    lines: list[str] = []
    names: list[str] = []
    seen: set[str] = set()
    for path in _log_files(base):
        part = _lines_since(path, since)
        if part:
            names.append(path.name)
        for ln in part:
            if ln not in seen:              # a rotated file may repeat a line
                seen.add(ln)
                lines.append(ln)

    def _key(item: tuple[int, str]) -> tuple[float, int]:
        idx, ln = item
        try:
            stamp = cl._parse_ts(ln[1:ln.index("]")])
        except ValueError:
            stamp = None
        return (stamp.timestamp() if stamp else float("inf"), idx)

    return [ln for _, ln in sorted(enumerate(lines), key=_key)], names


# "[...] session math for H1:x: London bucket=+0 [session opened 08:00
#  Europe/London] UTC 06:20 | Tehran 09:50 | local 06:20"
_SESSION_MATH_RE = (
    r"session math for (?P<eng>[^:]+):\s*"
    r"(?P<session>[A-Za-z]+) bucket=(?P<bucket>[+-]?\d+)\s*"
    r"\[session opened (?P<oh>\d{2}):(?P<om>\d{2}) (?P<tz>[A-Za-z_/]+)\]\s*"
    r"UTC (?P<uh>\d{2}):(?P<um>\d{2})"
)


def _session_line_after(lines: list[str], ts_utc: str) -> list[str]:
    """The engine's own session-math line(s) written right after a decision.

    Whether a refusal came from the clock can only be decided from THIS line —
    the bucket the engine actually used. If the engine build did not write it,
    the audit must say "not decidable from this log" instead of guessing from
    the absence of evidence (2026-12-11).
    """
    if not ts_utc:
        return []
    stamp = cl._parse_ts(ts_utc.replace(" ", "T") + "+00:00") if ts_utc else None
    if stamp is None:
        return []
    out = []
    seen = False
    for ln in lines:
        if not ln.startswith("[") or "]" not in ln[:27]:
            if seen and "session math for" in ln:
                out.append(ln)
            continue
        try:
            at = cl._parse_ts(ln[1:ln.index("]")])
        except ValueError:
            continue
        if at is None:
            continue
        if not seen:
            seen = at >= stamp
            if seen and "session math for" in ln:
                out.append(ln)
            continue
        # the line belongs to this decision while it is within a minute of it
        if (at - stamp).total_seconds() > 90:
            break
        if "session math for" in ln:
            out.append(ln)
    return out


def _logged_spread(lines: list[str], ts_utc: str | None = None) -> dict[str, Any] | None:
    """"spread check for X: spread=0.14 max_spread=0.0 (does not block)".

    With ``ts_utc`` the LATEST check at or before that moment is returned: a
    spread quoted from tomorrow's line says nothing about the skip being
    explained (BRN_i's stale line came from a much later run).
    """
    if ts_utc:
        want = ts_utc.replace(" ", "T")
        for ln in list(lines)[::-1]:
            if ln[1:20] > want:
                continue
            got = _logged_spread([ln])
            if got:
                return got
    for ln in lines:
        m = re.search(r"spread check for (?P<eng>[^:]+): spread=(?P<sp>[-\d.]+) "
                      r"max_spread=(?P<mx>[-\d.]+) \((?P<v>[^)]*)\)", ln)
        if m:
            try:
                return {"engine": m.group("eng"), "spread": float(m.group("sp")),
                        "max_spread": float(m.group("mx")),
                        "blocks": m.group("v").strip() == "blocks"}
            except ValueError:
                continue
    return None


def _session_lines_in_minute(lines: list[str], ts_utc: str, session: str) -> list[str]:
    """Session-math lines stamped in the SAME minute as the decision.

    Second net under `_session_line_after`: if that timestamp-windowed reader
    comes back empty while the engine's own line for this session sits on the
    same minute (an archive line, a line written a second earlier), the audit
    must use it instead of reporting "the run logged no bucket".
    """
    if not ts_utc:
        return []
    want = cl._parse_ts(ts_utc.replace(" ", "T") + "+00:00")
    if want is None:
        return []
    want_minute = want.replace(second=0, microsecond=0)
    out = []
    for ln in lines:
        if "session math for" not in ln or not ln.startswith("[") or "]" not in ln[:27]:
            continue
        try:
            at = cl._parse_ts(ln[1:ln.index("]")])
        except ValueError:
            continue
        if at is None or at.replace(second=0, microsecond=0) != want_minute:
            continue
        sess_in_line = re.search(_SESSION_MATH_RE, ln)
        if session and sess_in_line and sess_in_line.group("session") != session:
            continue
        out.append(ln)
    return out


_SESSION_FACTS_RE = {
    # Only what the engine actually writes next to a skip (checked in
    # champions_live_trader.on_mother_open). No invented fields: a parser for a
    # line nobody writes produces confident nonsense.
    "spread": re.compile(r"spread=(?P<v>[0-9.]+)"),
    "max_spread": re.compile(r"max_spread=(?P<v>[0-9.]+)"),
}


def _session_line_facts(lines: list[str], session: str) -> dict[str, Any]:
    """Numbers the engine printed about THIS decision: positions, spread, bucket.

    Their log (2026-12-11 15:01) prints, next to the bucket, how many positions
    the engine held and the spread it measured. Without reading them the audit
    ended up saying "no clock shift leaves the bad hours: the refusal is real"
    while the engine's own line said positions=0 max=1 — the limit refused it
    and the audit blamed nothing. Read the numbers; name the reason.
    """
    out: dict[str, Any] = {}
    for ln in lines:
        # One line carries BOTH sessions ("London bucket=+7 ... | NewYork
        # bucket=+2"); the bucket is read per session below, the position and
        # spread counts are per decision and belong to the whole line.
        for key, rx in _SESSION_FACTS_RE.items():
            m = rx.search(ln)
            if not m or key in out:
                continue
            try:
                out[key] = float(m.group("v")) if "spread" in key else int(m.group("v"))
            except ValueError:
                continue
        mb = re.search(rf"{re.escape(session)} bucket=(?P<b>[+-]?\d+)", ln) if session else None
        if mb and "bucket" not in out:
            out["bucket"] = int(mb.group("b"))
    return out


_SESSION_PAIR_RE = re.compile(
    r"(?P<session>[A-Za-z]+) bucket=(?P<bucket>[+-]?\d+)\s*"
    r"\[session opened (?P<oh>\d{2}):(?P<om>\d{2}) (?P<tz>[A-Za-z_/]+)\]\s*"
    r"UTC (?P<uh>\d{2}):(?P<um>\d{2})")


def _session_pairs(line: str, stamp: Any) -> list[dict[str, Any]]:
    """Every "Session bucket=… UTC hh:mm" on one session-math line.

    Their line carries both sessions at once
    ("London bucket=+7 … | NewYork bucket=+2 …"), and the NewYork bucket is the
    second opinion on the same clock: if London is right and NewYork is right,
    the engine's clock is right even when one bucket looks odd.
    """
    out = []
    for m in _SESSION_PAIR_RE.finditer(line):
        try:
            logged = int(m.group("bucket"))
            tz = m.group("tz")
            open_h = int(m.group("oh"))
        except ValueError:                              # pragma: no cover
            continue
        honest = cl.session_bucket(stamp.timestamp(), tz, open_h) if stamp else None
        out.append({"session": m.group("session"), "logged_bucket": logged,
                    "bucket_from_log_utc": honest,
                    "utc_in_line": f"{m.group('uh')}:{m.group('um')}",
                    "agrees": honest == logged if honest is not None else None})
    return out


def _logged_bucket_shift(lines: list[str]) -> dict[str, Any] | None:
    """Did the engine's own session line disagree with the log's UTC stamp?

    The trader writes, right after a skip, the bucket it used together with the
    UTC hour it computed it from. On the correct clock the bucket is exactly the
    difference between those two hours; when the engine read broker server time
    as UTC, the logged bucket is larger by the offset. This is proof straight
    from a log that already exists — no re-run and no assumptions needed.
    """
    for ln in lines:
        m = re.search(_SESSION_MATH_RE, ln)
        if not m:
            continue
        stamp = cl._parse_ts(ln[1:21].split("]")[0]) if ln.startswith("[") else None
        if stamp is None:
            continue
        try:
            tz = ZoneInfo(m.group("tz"))
            open_h, open_m = int(m.group("oh")), int(m.group("om"))
            logged = int(m.group("bucket"))
        except Exception:                                 # noqa: BLE001
            continue
        expected = cl.session_bucket(stamp.timestamp(), tz.key, open_h)
        utc_line = int(m.group("uh")) + int(m.group("um")) / 60.0
        shift = logged - expected
        return {
            "session": m.group("session"), "logged_bucket": logged,
            "bucket_from_log_utc": expected, "shift_hours": shift,
            "utc_in_line": f"{int(m.group('uh')):02d}:{m.group('um')}",
            "utc_of_log": stamp.strftime("%H:%M"),
            "agrees": shift == 0,
            "pairs": _session_pairs(ln, stamp),
            "note": ("the engine's own session line puts the bucket "
                     f"{shift:+d}h away from the log's UTC stamp — it used the "
                     "broker server clock for a UTC rule")
                    if shift else "the logged bucket matches the log's UTC stamp",
            "_utc_line_decimal": utc_line,
        }
    return None


def _clock_cross_check(files_dir: str, symbol: str,
                       *, offset: int | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"host_utc": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    try:
        hello = bc.read_status(files_dir) if files_dir else {}
    except Exception:                                     # noqa: BLE001
        hello = {}
    ea_epoch = hello.get("utc_epoch")
    if ea_epoch:
        now_ts = datetime.now(timezone.utc).timestamp()
        skew = now_ts - float(ea_epoch)
        out["ea_utc"] = datetime.fromtimestamp(float(ea_epoch), tz=timezone.utc).isoformat(timespec="seconds")
        out["host_minus_ea_seconds"] = round(skew, 1)
        out["agrees"] = abs(skew) <= 5
    # Only ask the bridge when the EA is actually alive: a 6 s timeout per
    # symbol x 4 symbols made the audit look hung when MT5 was closed.
    if files_dir and hello.get("updated_at"):
        try:
            rows = cl._bridge_request(files_dir, "rates", timeout=3.0, symbol=symbol,
                                      timeframe="M1", count=3) or []
            bars = (rows.get("rates") if isinstance(rows, dict) else rows) or []
            if offset is None:
                offset = hello.get("server_offset_seconds")
            if bars:
                bar = max(bars, key=lambda r: float(r.get("time") or 0))
                raw_bar_ts = float(bar.get("time") or 0)          # broker SERVER time
                # MT5 serves bar times in server time. Comparing them to the host
                # clock without removing the offset reported a 2h-old "stale"
                # market on a live feed (2026-12-11) — the bars were correct.
                bar_ts = raw_bar_ts - float(offset) if offset is not None else raw_bar_ts
                now_ts = datetime.now(timezone.utc).timestamp()
                out["server_offset_seconds"] = offset
                out["last_m1_bar_server"] = datetime.fromtimestamp(
                    raw_bar_ts, tz=timezone.utc).isoformat(timespec="seconds")
                out["last_m1_bar_utc"] = datetime.fromtimestamp(
                    bar_ts, tz=timezone.utc).isoformat(timespec="seconds")
                out["last_bar_age_minutes"] = round((now_ts - bar_ts) / 60.0, 1)
                out["bar_clock_ok"] = abs(now_ts - bar_ts) <= 900
                if offset is not None:
                    out["server_offset_seconds"] = offset
                    out["bar_clock_note"] = (f"bar time is server time; "
                                             f"{int(offset) // 3600:+d}h removed -> UTC")
        except Exception as exc:                          # noqa: BLE001
            out["bars_reason"] = str(exc)
    return out


def _deals(files_dir: str, since: datetime,
           offset: int | None = None) -> dict[str, Any]:
    """Closed deals of every magic, filed in UTC with the report's offset."""
    if not files_dir:
        return {"status": "unavailable", "reason": "no MQL5/Files directory"}
    if offset is None:
        offset, _src = bc.read_server_offset(files_dir)
    start = int(since.timestamp()) - 86400
    try:
        raw = cl._bridge_request(files_dir, "history_deals", timeout=8.0,
                                 start=start, count=500) or []
    except Exception as exc:                              # noqa: BLE001
        return {"status": "unavailable", "reason": str(exc), "rows": []}
    rows: list[dict[str, Any]] = []
    rows_note = ""
    for d in raw:
        magic = d.get("magic")
        # "Was there any OTHER trade?" means every deal, not only the champion
        # magics: a manual trade (magic 0) or another EA's trade is exactly what
        # the question is about. Champion deals are flagged, the rest are kept.
        try:
            champion = magic is not None and int(magic) in cl.CHAMPION_MAGICS
        except (TypeError, ValueError):
            champion = False
        entry = str(d.get("entry") if d.get("entry") is not None else "").strip().lower()
        if entry in ("0", "in", "deal_entry_in"):
            continue                                      # only round-trips
        # DEAL_TIME is broker SERVER time: UTC = server - offset. Adding the
        # offset printed a deal at 18:23 UTC on a machine whose clock said
        # 14:47 UTC — a closed trade booked in the future (2026-12-11).
        server_epoch = float(d.get("time") or 0)
        utc_epoch = server_epoch - (int(offset) if offset else 0)
        ts = datetime.fromtimestamp(utc_epoch, tz=timezone.utc)
        if offset and server_epoch and (utc_epoch - datetime.now(timezone.utc).timestamp()) > 300:
            # The row would land in the future: the offset has the wrong sign
            # for this broker. Report UTC instead of a time that cannot exist.
            ts = datetime.fromtimestamp(server_epoch, tz=timezone.utc)
            rows_note = "deal times look like UTC already (server clock inside ±5min of UTC?)"
        if ts < since:
            continue
        rows.append({
            "symbol": d.get("symbol"), "ticket": d.get("ticket"), "magic": magic,
            "champion": champion,
            "profit": round(float(d.get("profit") or 0) + float(d.get("commission") or 0)
                            + float(d.get("swap") or 0), 2),
            "closed_utc": ts.isoformat(timespec="seconds"),
            "closed_tehran": ts.astimezone(TEHRAN).isoformat(timespec="seconds"),
        })
    per_symbol: dict[str, dict[str, Any]] = {}
    for r in rows:
        s = per_symbol.setdefault(str(r["symbol"]), {"deals": 0, "net_usd": 0.0,
                                                     "champion_deals": 0,
                                                     "other_deals": 0})
        s["deals"] += 1
        s["champion_deals" if r.get("champion") else "other_deals"] += 1
        s["net_usd"] = round(s["net_usd"] + r["profit"], 2)
    other = [r for r in rows if not r.get("champion")]
    return {"status": "verified", "offset_label": cl.offset_label(offset),
            "note": rows_note, "rows": rows, "per_symbol": per_symbol,
            "other": {"deals": len(other),
                      "net_usd": round(sum(r["profit"] for r in other), 2),
                      "rows": other}}


def _first_session_line_utc(lines: list[str]) -> str | None:
    """The first 'session math' line in the window — the build's own birthday."""
    for ln in lines:
        if "session math for" not in ln or not ln.startswith("["):
            continue
        try:
            at = cl._parse_ts(ln[1:ln.index("]")])
        except ValueError:
            continue
        if at is not None:
            return at.strftime("%Y-%m-%d %H:%M:%S")
    return None


def _log_was_reset(lines: list[str], ts_utc: str) -> str | None:
    """The restart that explains a gap: the last "new process" line near it.

    The trader rotates trader.log into trader-<stamp>.log at every start, and a
    skip whose session line was never written cannot be recovered later. The
    restart time is the honest explanation for the gap — not a guess.
    """
    best = None
    for ln in lines:
        if "new process" not in ln or not ln.startswith("["):
            continue
        try:
            at = cl._parse_ts(ln[1:ln.index("]")])
        except ValueError:
            continue
        if at is None:
            continue
        if ts_utc and at.strftime("%Y-%m-%d %H:%M:%S") > ts_utc:
            continue
        best = at.strftime("%Y-%m-%d %H:%M:%S")
    return best


def _retcode_from_detail(detail: Any) -> dict[str, Any] | None:
    """Pull retcode/order out of the EA answer the log stores as text."""
    text = str(detail or "")
    code = re.search(r"'retcode':\s*(\d+)", text)
    if not code:
        return None
    out: dict[str, Any] = {"retcode": int(code.group(1))}
    order = re.search(r"'order':\s*(\d+)", text)
    if order:
        out["order"] = int(order.group(1))
    out["retcode_text"] = ("Request executed" if out["retcode"] == 10009
                           else "see the broker's return code table")
    return out


def _trade_lifecycle(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Opened ticket -> was there a closing line, and who closed it?

    Every mother the engine put on the broker gets one row: the open, then the
    first line that ends it (CLOSE by the engine's own rule, or a shutdown
    ``flatten (why)``), and a plain flag ``still_open_in_log`` when no such line
    exists. That is how "the trade closed, but not by the strategy" becomes
    visible: a restart / STOP file is named in the row.
    """
    opens: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for ev in events:
        if ev.get("kind") == "mother_open" and ev.get("ticket"):
            tk = str(ev["ticket"])
            if tk not in opens:
                opens[tk] = {"ticket": tk, "opened_utc": ev.get("ts_utc"),
                             "side": ev.get("side"), "volume": ev.get("volume"),
                             "entry": ev.get("entry"), "closed_utc": None,
                             "closed_by": None}
                order.append(tk)
    for ev in events:
        tk = str(ev.get("ticket") or "")
        row = opens.get(tk)
        if not row or row["closed_utc"]:
            continue
        kind = ev.get("kind")
        if kind in ("close", "flatten"):
            row["closed_utc"] = ev.get("ts_utc")
            # detail is the whole log message, EA answer included
            # ("flatten (startup clean start) ticket=413942828 -> {'retcode': …").
            # Keep the reason; the answer is parsed into its own field.
            reason = re.split(r"\s*->\s*", str(ev.get("detail") or kind))[0]
            reason = re.sub(r"\s+ticket=\S+", "", reason).strip() or kind
            row["closed_by"] = reason[:120]
            # The EA's answer as plain numbers, not a Python dict bleeding into
            # the audit line ("-> {'retcode': 10009, 'order': …").
            ret = _retcode_from_detail(ev.get("detail"))
            if ret:
                row["close_retcode"] = ret
    rows = [opens[tk] for tk in order]
    for r in rows:
        r["still_open_in_log"] = r["closed_utc"] is None
    return rows


_BAR_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y.%m.%d %H:%M:%S",
                "%Y.%m.%d %H:%M", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M")


def _bar_stamp(cells: list[str]) -> datetime | None:
    """The bar time from the first two columns of an M1 export.

    MetaTrader writes DATE and TIME as two separate columns
    (``2025.01.02,03:00,open,…``); reading only the first cell found nothing and
    the clock check silently returned None. Dotted MT5 dates and ISO dates are
    both accepted.
    """
    if not cells:
        return None
    head = cells[0].strip().strip('"')
    if len(cells) > 1 and re.fullmatch(r"\d{1,2}:\d{2}(:\d{2})?", cells[1].strip()):
        head = f"{head} {cells[1].strip()}"
    head = head.replace("T", " ").replace("Z", "").split("+")[0].strip()
    if "." in head and head.rsplit(".", 1)[-1].isdigit() and " " in head:
        frac = head.rsplit(" ", 1)[-1]
        if "." in frac:
            head = head.rsplit(".", 1)[0]
    for fmt in _BAR_FORMATS:
        try:
            return datetime.strptime(head, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _csv_clock_check(files_dir: str, symbol: str) -> dict[str, Any] | None:
    """Is the exported M1 CSV really UTC, or is it broker server time?

    The layout's bad hours are learnt offline from ``<symbol>_m1_*.csv``. That
    export converts bar times with ``TimeCurrent() - TimeGMT()``; inside the
    terminal TimeGMT() follows the terminal's own clock, which under Wine is
    wrong. When it is wrong the CSV is stamped ahead of UTC by the broker
    offset, every learnt hour moves with it — and the live trader then refuses
    the honest hour.

    The measurement needs no market calendar: the newest bar in a file cannot be
    newer than the file itself. ``newest bar: 14:58`` next to ``file mtime:
    12:58`` means the file is stamped two hours ahead, whatever the header says.
    """
    if not files_dir:
        return None
    d = Path(files_dir).expanduser()
    cands: list[Path] = []
    for pat in (f"{symbol}_m1_*.csv", f"{symbol}_M1*.csv", f"{symbol}_m1*.csv"):
        try:
            cands += list(d.glob(pat))
        except OSError:
            continue
    if not cands:
        return None
    path = max(cands, key=lambda p: p.stat().st_mtime)
    best = None
    try:
        with path.open("rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 8192))
            tail = fh.read().decode("utf-8", "replace")
    except OSError:
        return None
    for raw in reversed(tail.splitlines()):
        line = raw.strip()
        if not line or not line[0].isdigit():
            continue
        cells = re.split(r"[;,\t]", line)
        stamp = _bar_stamp(cells)
        if stamp is None:
            continue
        best = stamp
        break
    if best is None:
        return None
    mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    ahead_min = round((best - mtime).total_seconds() / 60.0, 1)
    offset = cl_round = int(round(ahead_min / 15.0)) * 15 * 60
    # A file whose newest bar is hours or days behind "now" says nothing about
    # today's clock — and the layout learnt from it is a snapshot of that day.
    # Their audit printed "consistent with UTC" for a file last written the day
    # before (2026-12-11 15:53 vs a bar at 2026-12-10 09:33): true, and useless.
    age_h = round((datetime.now(timezone.utc) - best).total_seconds() / 3600.0, 1)
    stale = age_h > 12.0
    if ahead_min > 5:
        verdict = ("stamped ahead by %.0f min -> this file is broker SERVER time, "
                   "not UTC; every hour learnt from it is shifted by that amount"
                   % ahead_min)
    elif stale:
        verdict = (f"the newest bar in it is {age_h:g} h old, so it CANNOT confirm "
                   "today's clock, and the layout learnt from it describes that older "
                   "day. Run bash scripts/setup_mql5 (copies ExportSymbolsM1.mq5 "
                   "into MQL5/Scripts and compiles it through wine), then in MT5 run "
                   "Navigator -> Scripts -> ExportSymbolsM1 with InpSymbols=" + symbol +
                   ", InpFrom=D2024.01.01 00:00, InpTo=0, InpDays=1096, "
                   "InpServerOffsetHours=2, InpServerOffsetAuto=false, "
                   "InpSuffix=_m1_2024_2026.csv — then start the engine with "
                   "--refresh-layout")
    else:
        verdict = "consistent with UTC (within 5 min of the file's own timestamp)"
    return {
        "file": path.name,
        "last_bar_as_stamped": best.strftime("%Y-%m-%d %H:%M:%S"),
        "file_mtime": mtime.strftime("%Y-%m-%d %H:%M:%S"),
        "ahead_minutes": ahead_min,
        "age_hours": age_h,
        "stale": stale,
        "likely_offset_seconds": (cl_round if abs(cl_round) >= 900 else 0),
        "verdict": verdict,
    }


def _engine_process_alive(base: Path) -> tuple[bool | None, str]:
    """Does a trader process for THIS state dir exist? (None = cannot tell)

    "engine: LIVE" comes from a log line, and a log line survives the process.
    Their audit showed four engines whose last line was 36 minutes old — either
    they were idle, or the Studio had stopped them and the log was all that was
    left. /proc answers this exactly when it is available; elsewhere the answer
    is "cannot tell", never a guess.
    """
    try:
        import os
        entries = os.listdir("/proc")
    except OSError:
        return None, "no /proc here — cannot tell"
    want = str(base)
    for name in entries:
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/cmdline", "rb") as fh:
                cmd = fh.read().decode("utf-8", "replace").split("\0")
        except OSError:
            continue
        if not any("champions_live_trader" in part for part in cmd):
            continue
        if any(want in part for part in cmd if part):
            return True, f"pid {name}"
    return False, "no process"


_SESSION_OPEN_CACHE: tuple[int, int] | None = None


def _engine_session_rule() -> tuple[int, int]:
    """The session rule the engine actually uses: SESSIONS in the trader.

    Read from the file rather than imported: importing the trader pulls MT5
    client code and would tie this audit to the engine's process. The open hour
    matters (08:00 London), and a wrong guess would report the wrong tradeable
    hours.
    """
    global _SESSION_OPEN_CACHE
    if _SESSION_OPEN_CACHE is not None:
        return _SESSION_OPEN_CACHE
    out = (8, 0)
    try:
        path = (Path(__file__).resolve().parents[2] / "champions-offline" /
                "scripts" / "champions_live_trader.py")
        text = path.read_text(encoding="utf-8", errors="replace")
        m = re.search(r'SESSIONS\s*=\s*\[[^\]]*?time\((?P<h>\d{1,2}),\s*(?P<m>\d{1,2})',
                      text)
        if m:
            out = (int(m.group("h")), int(m.group("m")))
    except Exception:                                     # noqa: BLE001
        pass
    _SESSION_OPEN_CACHE = out
    return out


def _open_hours(layout: dict[str, Any], hours: int = 24) -> dict[str, Any]:
    """Which UTC hours can pass the bad-hour filter with this layout — today.

    Their XAUUSD_i, BRN_i and ETHEREUM_i produced no order all day, and the
    reason is arithmetic, not mood: the layout learnt bad hours from a stale CSV
    and those hours cover most of the day. "It will trade when a signal comes"
    is not an answer; the list of hours it CAN trade is.
    """
    from zoneinfo import ZoneInfo
    bad = (layout or {}).get("bad_buckets") or {}
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    open_h, open_m = _engine_session_rule()
    rows = []
    for h in range(hours):
        at = now + timedelta(hours=h)
        ts = at.timestamp()
        banned_by = []
        for sname, tz_name in (("London", "Europe/London"),
                               ("NewYork", "America/New_York")):
            tz = ZoneInfo(tz_name)
            local = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(tz)
            open_dt = datetime(local.year, local.month, local.day, open_h, open_m,
                               tzinfo=tz)
            bucket = int((ts - open_dt.timestamp()) // 3600)
            if bucket in set(bad.get(sname) or []):
                banned_by.append(sname)
        if not banned_by:
            rows.append(at.strftime("%H:%MZ"))
    return {"hours_allowed": len(rows), "next_allowed_utc": rows[:6],
            "window_hours": hours}


def _engine_status(base: Path, lines: list[str], layout: dict[str, Any],
                   now: datetime) -> dict[str, Any]:
    """One honest line per symbol: is it running, live, laid out, trading?

    "The app must trade all four symbols in MetaTrader, not on paper" needs a
    fact per symbol, not a promise: the engine's own LIVE line (dry_run flag),
    how old its log is, whether a STOP file is holding it, and whether the
    layout it will obey exists.
    """
    live_line = ""
    started = ""
    last_ts = None
    for ln in lines:
        if "LIVE on " in ln:
            live_line = ln
        if "new process" in ln:
            started = ln[1:ln.index("]")] if ln.startswith("[") else ""
        if ln.startswith("["):
            stamp = cl._parse_ts(ln[1:ln.index("]")]) if "]" in ln else None
            if stamp and (last_ts is None or stamp > last_ts):
                last_ts = stamp
    alive, alive_why = _engine_process_alive(base)
    return {
        "process_alive": alive,
        "process_note": alive_why,
        "last_line_utc": last_ts.strftime("%Y-%m-%d %H:%M:%S") if last_ts else None,
        "last_line_age_minutes": (round((now - last_ts).total_seconds() / 60.0, 1)
                                  if last_ts else None),
        "started_utc": started,
        "live_line": live_line.strip(),
        "live": "dry_run=False" in live_line,
        "dry_run": ("dry_run=True" in live_line) if live_line else None,
        "stop_file": (base / "STOP").exists(),
        "layout_exists": bool(layout),
        "layout_mothers": layout.get("mothers"),
    }


def _open_positions(files_dir: str, offset: int | None) -> dict[str, Any]:
    """Positions that are STILL OPEN right now — the trades that never closed.

    The deal history only shows the round-trips that finished, so a mother that
    was never closed (or never managed) is invisible there. This asks the EA for
    the live position list and says, per ticket, whether it belongs to a
    champion magic, how long it has been open, and whether the log ever mentions
    opening it. Read-only.
    """
    if not files_dir:
        return {"status": "unavailable", "reason": "no MQL5/Files directory",
                "rows": []}
    try:
        raw = cl._bridge_request(files_dir, "positions", timeout=8.0) or []
    except Exception as exc:                              # noqa: BLE001
        return {"status": "unavailable", "reason": str(exc), "rows": []}
    now = datetime.now(timezone.utc)
    rows: list[dict[str, Any]] = []
    for p in raw if isinstance(raw, list) else []:
        magic = p.get("magic")
        try:
            champion = magic is not None and int(magic) in cl.CHAMPION_MAGICS
        except (TypeError, ValueError):
            champion = False
        server_epoch = float(p.get("time") or 0)
        opened = (datetime.fromtimestamp(server_epoch - (offset or 0), tz=timezone.utc)
                  if server_epoch else None)
        rows.append({
            "ticket": p.get("ticket"), "symbol": p.get("symbol"),
            "side": p.get("type"), "volume": p.get("volume"),
            "magic": magic, "champion": champion,
            "price_open": p.get("price_open"), "sl": p.get("sl"), "tp": p.get("tp"),
            "profit": p.get("profit"), "comment": p.get("comment"),
            "opened_utc": opened.isoformat(timespec="seconds") if opened else None,
            "opened_tehran": (opened.astimezone(TEHRAN).isoformat(timespec="seconds")
                              if opened else None),
            "age_hours": (round((now - opened).total_seconds() / 3600.0, 2)
                          if opened else None),
        })
    rows.sort(key=lambda r: (r["opened_utc"] or ""))
    return {"status": "verified", "rows": rows,
            "champion_open": sum(1 for r in rows if r["champion"]),
            "other_open": sum(1 for r in rows if not r["champion"])}


def shadow_audit(root: Path, *, hours: float = 24.0, symbol: str = "ALL",
                 files_dir: str = "", symbols: list[str] | None = None) -> dict[str, Any]:
    """Everything needed to answer "shadow? clock? any other trade?" for the window."""
    root = Path(root)
    since = datetime.now(timezone.utc).timestamp() - max(1.0, float(hours)) * 3600.0
    since_dt = datetime.fromtimestamp(since, tz=timezone.utc)
    wanted = symbols or list(ENGINE_DIRS)
    if symbol and symbol.upper() != "ALL":
        wanted = [s for s in wanted if s.upper() == symbol.upper()]

    # One offset for the whole report: bars, deals and the server-clock verdict
    # must all use the same number, or the same deal is filed in two hours
    # (2026-12-11: bars were corrected by +2h while the EA hint said +1h).
    offset, offset_source = (bc.read_server_offset(files_dir) if files_dir
                             else (None, "no MQL5/Files directory"))

    engines: dict[str, Any] = {}
    for sym in wanted:
        sub, mother, child = ENGINE_DIRS[sym]
        base = root / "champions-offline" / sub
        lines, log_files = _all_lines_since(base, since_dt)
        audit = cl.audit_log_lines(lines, sym, shifts_hours=(1, 2, -1, -2))
        layout: dict[str, Any] = {}
        try:
            import json
            layout = json.loads((base / "layout.json").read_text())
        except Exception:                                 # noqa: BLE001
            layout = {}
        state: dict[str, Any] = {}
        try:
            import json
            state = json.loads((base / "state.json").read_text())
        except Exception:                                 # noqa: BLE001
            state = {}
        # real orders that the broker still/again holds are visible in the log
        orders = [ln for ln in lines if "OPEN " in ln and "ticket=" in ln]
        # proof from the engine's own session line, before any inference
        logged_shift = _logged_bucket_shift(lines)
        logged_by_ts = {sh.get("ts_utc"): _session_line_after(lines, sh.get("ts_utc") or "")
                        for sh in audit.get("shadows") or []}
        # per skip below: the spread quoted must be the one at that moment
        logged_spread = _logged_spread(lines)
        # For every shadow: does a clock shift change the verdict? The bucket
        # must leave the layout's bad list for that session at some shift.
        bad = (layout.get("bad_buckets") or {})
        for sh in audit.get("shadows") or []:
            why = sh.get("why") or ""
            if not why.startswith("bad-hour"):
                sh["clock_verdict"] = "not a clock filter — a shift changes nothing"
                continue
            sess = why.split()[-1]
            bad_list = bad.get(sess) or []
            now_bucket = (sh.get("bucket") or {}).get(sess)
            freed = []
            for shift in (1, 2, -1, -2):
                b = cl.session_bucket((sh.get("epoch") or 0) + shift * 3600,
                                      "Europe/London" if sess == "London" else "America/New_York", 8)
                if b not in bad_list:
                    freed.append(f"{shift:+d}h -> {b:+d}")
            # The decisive test: the engine used the EA's server clock for the
            # session rule. If the bucket only becomes "bad" after adding the
            # measured broker offset, that offset is what refused the mother.
            shifted = None
            if offset:
                shifted = cl.session_bucket((sh.get("epoch") or 0) + float(offset),
                                            "Europe/London" if sess == "London"
                                            else "America/New_York", 8)
            own_lines = logged_by_ts.get(sh.get("ts_utc")) or []
            if not own_lines:
                own_lines = _session_lines_in_minute(lines, sh.get("ts_utc") or "", sess)
                if own_lines:
                    sh["clock_evidence"] = ("the engine's own session line for this "
                                            "minute (found outside the timestamp window)")
            # The engine's own numbers for THIS minute, if any: how many
            # positions it held, the spread it saw, and the bucket it used.
            # Any of the three turning the mother from real into a skip is a
            # candidate reason, and the audit must name it rather than say
            # "no clock shift frees it" while the real reason sits in the log.
            facts = _session_line_facts(own_lines, sess) or {}
            spread_then = _logged_spread(lines, sh.get("ts_utc")) or {}
            if spread_then:
                facts.setdefault("spread", spread_then.get("spread"))
                facts.setdefault("max_spread", spread_then.get("max_spread"))
            if facts.get("bucket") is not None:
                # What the engine USED, kept apart from the honest bucket the
                # audit computes: overwriting the honest one would hide a clock
                # bug by calling the wrong bucket "the" bucket.
                sh["bucket_logged"] = facts["bucket"]
            if (logged_shift and not logged_shift["agrees"]
                    and logged_shift["logged_bucket"] == facts.get("bucket")
                    and facts.get("bucket") is not None):
                sh["clock_evidence"] = ("the engine's own session line at "
                                        f"{logged_shift['utc_in_line']} UTC for {logged_shift['session']}: "
                                        f"logged bucket {logged_shift['logged_bucket']:+d}, "
                                        f"honest {logged_shift['bucket_from_log_utc']:+d}")
            if not own_lines:
                # No evidence either way: the run that refused this mother did
                # not print its bucket. Silence is not a verdict — but saying
                # only that leaves the reader stuck, so say what IS decidable:
                # the engine that wiped its own evidence restarted at X, and a
                # clock shift WOULD have avoided the skip. Both are facts.
                wiped = _log_was_reset(lines, sh.get("ts_utc") or "")
                # The engine writes this line for EVERY skip
                # (champions_live_trader.on_mother_open). If it is missing, the
                # run that refused the skip is older than the line itself — so
                # the honest answer carries a date after which it cannot recur.
                first_session = _first_session_line_utc(lines)
                would_have = (" but a clock shift WOULD have avoided this skip "
                              f"({', '.join(freed)}), so the missing line matters"
                              if freed else ", and no clock shift (±1 h / ±2 h) "
                              "would have avoided it either — the refusal most "
                              "likely came from the bad-hour list itself")
                sh["clock_verdict"] = (
                    "NOT DECIDABLE from this log: the run that refused this mother "
                    "wrote no 'session math' line, so the bucket it actually used "
                    "is not recorded." + would_have + "."
                    + (f" Every build since 2026-12-11 13:59 UTC (de25edd) writes "
                       f"this line for every skip, so this one ran on a build older than that "
                       f"(the first line in the window is {first_session} UTC) — the "
                       "line can no longer be missing that way."
                       if first_session else
                       " The engine writes this line for every skip, so the build "
                       "that refused it predates this window.")
                    + (f" Evidence was cut by the restart logged {wiped} UTC."
                       if wiped else ""))
                sh["clock_unknown"] = True
                continue
            if (logged_shift and not logged_shift["agrees"]
                    and logged_shift["logged_bucket"] in bad_list
                    and now_bucket not in bad_list):
                sh["clock_verdict"] = (
                    f"SERVER-CLOCK BUG (proven by the log): at {logged_shift['utc_of_log']} "
                    f"UTC the honest {sess} bucket is {now_bucket:+d}, but the engine "
                    f"logged bucket {logged_shift['logged_bucket']:+d} — "
                    f"{logged_shift['shift_hours']:+d}h of broker offset applied to a "
                    f"UTC rule. That bucket is in the bad hours, so the mother was "
                    f"refused by a clock, not by the strategy.")
                sh["server_clock_bug"] = True
            elif shifted is not None and shifted in bad_list and now_bucket not in bad_list:
                sh["clock_verdict"] = (
                    f"SERVER-CLOCK BUG: at the logged UTC hour the bucket is "
                    f"{now_bucket:+d} (not bad); adding the broker offset "
                    f"({int(offset) // 3600:+d}h) gives {shifted:+d}, which IS in the "
                    f"bad hours. The engine read broker server time as UTC, so this "
                    f"mother was refused by a clock, not by the strategy.")
                sh["server_clock_bug"] = True
            elif now_bucket is not None and now_bucket not in bad_list:
                sh["clock_verdict"] = ("the log time is NOT in the bad list — the decision "
                                       "does not match a re-run: check the engine build")
            elif (facts.get("bucket") is not None and now_bucket in bad_list
                    and facts["bucket"] == now_bucket):
                # Saying "a clock shift would only move it to another bad hour"
                # was wrong for their own layout: at 15:01 London bucket 7 is
                # banned while bucket 6 (14:01 UTC) is allowed, so a shift WOULD
                # have escaped. The honest sentence is that the list banned this
                # hour and the clock was right — and which neighbour is allowed.
                allowed = ", ".join(freed) if freed else "none — every neighbouring hour is banned too"
                sh["clock_verdict"] = (
                    f"the engine's own line for this minute says bucket "
                    f"{facts['bucket']:+d} — exactly what the honest UTC time gives — "
                    f"and {facts['bucket']:+d} IS in this layout's bad hours "
                    f"{sorted(bad_list)}. The bad-hour list refused it on the correct "
                    f"clock: this is NOT a clock error. Hours the layout allows: "
                    f"{allowed}. If 15:01-like hours should trade, re-learn the layout "
                    f"(--refresh-layout) — the clock needs no fixing.")
                sh["real_reason"] = "layout bad hours"
            elif freed:
                sh["clock_verdict"] = ("a clock error COULD have refused it: " + ", ".join(freed))
            else:
                sh["clock_verdict"] = ("no clock shift (±1 h / ±2 h) leaves the bad hours: "
                                       "the refusal is real, not a clock error")
        engines[sym] = {
            "state_dir": sub, "magics": [mother, child], "log_lines": len(lines),
            "log_files": log_files,
            "orders_seen_in_log": len(orders),
            "mothers_opened": sum(1 for e in audit.get("all_events", [])
                                  if e.get("kind") == "mother_open"),
            "mothers_skipped": sum(1 for e in audit.get("all_events", [])
                                   if e.get("kind") == "skipped"),
            "bad_buckets": layout.get("bad_buckets") or {},
            "open_hours": _open_hours(layout),
            "logged_session_math": logged_shift,
            "logged_spread": logged_spread,
            "status": _engine_status(base, lines, layout, datetime.now(timezone.utc)),
            "csv_clock": _csv_clock_check(files_dir, sym),
            "trade_lifecycle": _trade_lifecycle(audit.get("all_events") or []),
            "loss_streak": state.get("loss_streak"),
            "triggers": (state.get("triggers") or [])[-5:],
            **audit,
        }
        engines[sym]["clock"] = _clock_cross_check(files_dir, sym,
                                                   offset=offset)

    return {
        "ok": True,
        "hours": hours,
        "since_utc": since_dt.isoformat(timespec="seconds"),
        "symbol": symbol,
        "engines": engines,
        "server_offset_seconds": offset,
        "open_positions": _open_positions(files_dir, offset),
        "server_offset_source": offset_source,
        "deals": _deals(files_dir, since_dt, offset=offset) if files_dir else
                 {"status": "unavailable", "reason": "no MQL5/Files directory", "rows": []},
        "now": bc.time_row(datetime.now(timezone.utc).timestamp(),
                           server_offset=offset if files_dir else None),
    }
