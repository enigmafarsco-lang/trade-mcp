"""Broker clock and EA connection state for the champion Studio views.

Two separate problems this module solves, both visible on 2026-12-11:

1. **Three clocks, one table.** The engine log is UTC, the trader's own
   display was Tehran (UTC+3:30) and MT5 deals carry *broker server* time
   (usually UTC+2/+3, and it moves with DST). Showing a "srv" stamp next to
   a Tehran stamp without stating the offset made trades look hours off.
   :func:`time_row` returns all of them, with the server offset that was
   actually measured, so every view can print ``srv (UTC+3)`` explicitly.

2. **A silent EA is not a stopped engine.** When the TradeMCPFile bridge
   stops answering, the trader logs ``WARN loop error: ... no answer for
   'tick'`` every poll (thousands of lines between 00:31 and 08:17 UTC on
   2026-12-11) while the actual trade history stays in MT5. The Studio can
   say which of the two is broken if it probes ``status.json`` and ``ping``
   independently of the engine processes: :func:`probe_ea`.

Both functions are pure/read-only and never raise: they are called from an
HTTP handler that must keep serving the page.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

TEHRAN = timezone(timedelta(hours=3, minutes=30), "Asia/Tehran")
DAY = "%Y-%m-%d %H:%M:%S"

# Server clocks in this range are plausible for MT5 brokers (UTC-11..UTC+14).
MAX_OFFSET = 14 * 3600
# The measured offsets move in quarter hours (and DST shifts by one hour).
ROUND_TO = 900


def _stamp(value: Any) -> datetime | None:
    """Parse the stamps the EA and the Studio write (epoch or ISO-ish text)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        if number > 100_000_000_000:  # milliseconds
            number /= 1000.0
        if number <= 0:
            return None
        return datetime.fromtimestamp(number, tz=timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    try:
        return _stamp(float(text))
    except ValueError:
        pass
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def read_server_offset(files_dir: str | Path) -> tuple[int | None, str]:
    """(server offset in seconds, where it came from) — one measurement, one way.

    ``server_epoch``/``server_offset_seconds`` are *broker server wall clock*
    epochs, so the offset is simply ``server_epoch - now``; no ``TimeGMT``
    inside the terminal is trusted for this (under Wine that clock is often
    wrong). Every consumer — the audit's deals, the bar clock, the live trader —
    must use this function, otherwise the same deal is filed in two hours.

    2026-12-11: the audit turned bar times into UTC with the full measured
    offset (+2h) but the deal history with ``plausible_offset`` of the EA's own
    ``server_offset_seconds``, which the EA computed as ``TimeCurrent() -
    TimeGMT()`` and which came back as +1h. The bar line then said "+1h removed"
    while the deals were filed at +2h — the same day, two clocks.
    """
    data = read_status(files_dir) or {}
    server = _stamp(data.get("server_epoch"))
    if server is not None:
        offset = plausible_offset((server - datetime.now(timezone.utc)).total_seconds())
        if offset is not None:
            return offset, "status.json server_epoch vs host-utc"
    raw = data.get("server_offset_seconds")
    hint = plausible_offset(raw)
    if hint is not None:
        return hint, "ea-gmt hint (server_epoch unavailable)"
    return None, "unmeasured"


def plausible_offset(seconds: Any, tolerance: int = 2) -> int | None:
    """Clip a raw server-minus-UTC delta to a believable broker offset.

    Only (|offset| <= 14 h) and quarter-hour-aligned values are accepted;
    anything else means one of the two clocks was misread and must not be
    presented as a verified server time.
    """
    try:
        delta = int(round(float(seconds)))
    except (TypeError, ValueError):
        return None
    if abs(delta) > MAX_OFFSET:
        return None
    rounded = int(round(delta / ROUND_TO)) * ROUND_TO
    return rounded if abs(delta - rounded) <= tolerance else None


def measure_offset(server_epoch: Any, utc_epoch: Any) -> int | None:
    """Broker clock minus UTC, from two epochs (None when unmeasurable)."""
    server, utc = _stamp(server_epoch), _stamp(utc_epoch)
    if server is None or utc is None:
        return None
    return plausible_offset((server - utc).total_seconds())


def offset_label(offset: int | None) -> str:
    """``UTC``, ``UTC+3``, ``UTC+3:30`` or ``UTC?`` for a measured offset."""
    if offset is None:
        return "UTC?"
    minutes = int(offset) // 60
    sign = "+" if minutes >= 0 else "-"
    minutes = abs(minutes)
    hours, rest = divmod(minutes, 60)
    if rest:
        return f"UTC{sign}{hours}:{rest:02d}"
    return f"UTC{sign}{hours}" if hours else "UTC"


def time_row(ts_utc: Any, *, server_offset: int | None = None) -> dict[str, Any]:
    """One instant in the three clocks the user compares.

    ``srv`` is the broker wall clock; it is only filled when the offset was
    measured, and ``srv_offset`` says which offset that was (None otherwise)
    so the UI never shows an unlabelled server time again.
    """
    utc = _stamp(ts_utc)
    if utc is None:
        return {"epoch": None, "utc": "", "tehran": "", "srv": None,
                "srv_offset": None, "srv_label": offset_label(server_offset)}
    srv = utc + timedelta(seconds=int(server_offset)) if server_offset is not None else None
    return {
        "epoch": utc.timestamp(),
        "utc": utc.strftime(DAY),
        "tehran": utc.astimezone(TEHRAN).strftime(DAY),
        "srv": srv.strftime(DAY) if srv is not None else None,
        "srv_offset": server_offset,
        "srv_label": offset_label(server_offset),
    }


def _bridge_root(files_dir: str | Path) -> Path:
    return Path(files_dir).expanduser() / "trade-mcp"


def read_status(files_dir: str | Path) -> dict[str, Any]:
    """The EA heartbeat exactly as written, or ``{}``."""
    path = _bridge_root(files_dir) / "status.json"
    for _ in range(2):  # the EA may be mid-write
        try:
            raw = path.read_text(encoding="utf-8-sig", errors="replace").strip()
        except OSError:
            return {}
        if not raw:
            time.sleep(0.02)
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            time.sleep(0.02)
            continue
        return data if isinstance(data, dict) else {}
    return {}


def heartbeat_age(files_dir: str | Path, data: dict[str, Any] | None = None) -> float | None:
    """Seconds since the EA last wrote status.json (its own clock first)."""
    data = read_status(files_dir) if data is None else data
    if not data:
        return None
    updated = _stamp(data.get("updated_at"))
    if updated is not None:
        age = time.time() - updated.timestamp()
        if -5.0 <= age <= 86_400.0:
            return max(0.0, age)
    try:
        return max(0.0, time.time() - (_bridge_root(files_dir) / "status.json").stat().st_mtime)
    except OSError:
        return None


# One attempt to reopen MetaTrader per this many seconds, no matter how many
# panels ask. Without it every 5-second poll would start a terminal.
_OPEN_ATTEMPT_AT: float = float("-inf")
_OPEN_ATTEMPT_RESULT: dict[str, Any] = {}
OPEN_COOLDOWN = 60.0


def ensure_terminal(*, stale_after: float = 10.0) -> dict[str, Any]:
    """If the EA is gone because MT5 is closed, open it — once per minute.

    The EA only answers while the terminal runs, so "EA down" is usually "the
    terminal is closed". Reporting that forever is not an answer (2026-12-11:
    the Studio said EA down and waited while MT5 was simply not open).
    """
    global _OPEN_ATTEMPT_AT, _OPEN_ATTEMPT_RESULT
    import time as _time

    if _time.monotonic() - _OPEN_ATTEMPT_AT < OPEN_COOLDOWN:
        return _OPEN_ATTEMPT_RESULT
    _OPEN_ATTEMPT_AT = _time.monotonic()
    try:
        from trade_mcp import mt5_terminal

        _OPEN_ATTEMPT_RESULT = mt5_terminal.open_terminal()
    except Exception as exc:                              # noqa: BLE001
        _OPEN_ATTEMPT_RESULT = {"ok": False, "started": False,
                                "reason": f"could not check MetaTrader: {exc}"}
    return _OPEN_ATTEMPT_RESULT


def ensure_terminal_if_closed() -> dict[str, Any] | None:
    """Open MetaTrader only when it is *not running*; ``None`` otherwise.

    The terminal is the authority: when it runs and the EA is silent, the answer
    is "the EA is not on a chart / algo trading is off", and starting a second
    terminal would not help. Shared by every caller so the 60 s cooldown applies
    once, not once per panel.
    """
    try:
        from trade_mcp import mt5_terminal

        if mt5_terminal.running():
            return None
    except Exception:                                     # noqa: BLE001
        return None
    return ensure_terminal()


def probe_ea(files_dir: str | Path, *, stale_after: float = 8.0,
             ping_timeout: float = 3.0, open_if_closed: bool = True) -> dict[str, Any]:
    """Is the EA answering right now, and what is the broker clock?

    ``ea_connected`` is True only when the heartbeat is fresh AND a ``ping``
    round-trip came back inside ``ping_timeout`` seconds. ``server_time`` /
    ``server_epoch`` / ``server_offset_seconds`` come from that ping, so this
    is a measurement, not an assumption.
    """
    out: dict[str, Any] = {
        "ok": False,
        "ea_connected": False,
        "ea_version": None,
        "heartbeat_age_seconds": None,
        "server_time": None,
        "server_epoch": None,
        "server_offset_seconds": None,
        "server_offset_label": "UTC?",
        "server_offset_source": "",
        "server_offset_ea_hint": None,
        "host_clock_matches_ea": None,
        "reason": "",
    }
    if not str(files_dir or "").strip():
        out["reason"] = "no MT5 MQL5/Files directory (set TRADE_MCP_FILES_DIR)"
        return out
    data = read_status(files_dir)
    age = heartbeat_age(files_dir, data)
    out["heartbeat_age_seconds"] = None if age is None else round(age, 2)

    def _maybe_open() -> None:
        """The EA is gone: if the terminal is closed, open it (once a minute)."""
        if not open_if_closed:
            return
        state = ensure_terminal_if_closed()
        if state is not None:
            out["terminal"] = state

    if not data:
        out["reason"] = "no status.json - is TradeMCPFile.mq5 attached to a chart?"
        _maybe_open()
        return out

    out["ea_version"] = data.get("version")
    out["server_epoch"] = data.get("server_epoch")
    alive = bool(data.get("alive", True))
    fresh = alive and age is not None and age <= stale_after
    if not fresh:
        out["reason"] = (
            f"EA heartbeat is stale ({age:.0f}s old) - terminal closed, EA removed "
            "or algorithmic trading off"
            if age is not None else "EA heartbeat unavailable"
        )
        _maybe_open()
        return out
    # Fresh heartbeat: confirm with a real round-trip (the EA could be alive
    # but not draining the inbox).
    try:
        from trade_mcp.bridge.file import FileBridge

        pong = FileBridge(files_dir, timeout=ping_timeout).request("ping") or {}
        out["ea_connected"] = bool(pong.get("pong"))
        out["ea_version"] = pong.get("ea_version") or out["ea_version"]
        out["server_time"] = pong.get("server_time")
        out["server_epoch"] = pong.get("epoch") if pong.get("epoch") is not None else out["server_epoch"]
        # v1.02 sends the EA's own server-minus-GMT delta, but inside MT5
        # TimeGMT() is derived from the *terminal's local clock*, and under
        # Wine that clock is often misconfigured. So the EA delta is only a
        # hint: it is cross-checked against this machine's UTC (the host clock
        # the trader's own timestamps come from). They usually differ by the
        # few milliseconds of the file round-trip.
        raw = pong.get("server_offset_seconds")
        host = measure_offset(out["server_epoch"], time.time())
        ea_hint = plausible_offset(raw)
        offset = host if host is not None else ea_hint
        out["server_offset_seconds"] = offset
        out["server_offset_label"] = offset_label(offset)
        out["server_offset_source"] = "host-utc" if host is not None else ("ea-gmt" if ea_hint is not None else "")
        out["server_offset_ea_hint"] = offset_label(ea_hint) if ea_hint is not None else None
        out["host_clock_matches_ea"] = (ea_hint == host) if (ea_hint is not None and host is not None) else None
        if not out["ea_connected"]:
            out["reason"] = "the EA answered status.json but not 'ping'"
    except Exception as exc:  # noqa: BLE001 - any bridge failure is "not connected"
        out["reason"] = f"ping failed: {type(exc).__name__}: {exc}"
        _maybe_open()
        # No ping, but status.json still carries the EA's own server clock
        # (v1.02 writes it every second). Host UTC is preferred here too, for
        # the same Wine reason; the tolerance absorbs the heartbeat age.
        offset, source = None, ""
        if out["server_epoch"] is not None:
            server = _stamp(out["server_epoch"])
            if server is not None:
                offset = plausible_offset(server.timestamp() - time.time(), tolerance=90)
                source = "host-utc" if offset is not None else ""
        if offset is None:
            offset = plausible_offset(data.get("server_offset_seconds"))
            source = "ea-gmt" if offset is not None else ""
        out["server_offset_seconds"] = offset
        out["server_offset_label"] = offset_label(offset)
        out["server_offset_source"] = source
    out["ok"] = True
    return out


_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_LOCK = None  # created lazily so importing this module stays cheap


def probe_ea_cached(files_dir: str | Path, *, ttl: float = 15.0,
                    stale_after: float = 8.0, ping_timeout: float = 3.0) -> dict[str, Any]:
    """``probe_ea`` memoised for ``ttl`` seconds (a ping is a file round-trip)."""
    global _CACHE_LOCK
    key = str(files_dir or "")
    now = time.monotonic()
    hit = _CACHE.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    if _CACHE_LOCK is None:
        import threading

        _CACHE_LOCK = threading.Lock()
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit and time.monotonic() - hit[0] < ttl:
            return hit[1]
        try:
            result = probe_ea(files_dir, stale_after=stale_after, ping_timeout=ping_timeout)
        except Exception as exc:  # noqa: BLE001 - never break a page render
            result = {"ok": False, "ea_connected": False, "reason": f"{type(exc).__name__}: {exc}",
                      "server_offset_seconds": None, "server_offset_label": "UTC?",
                      "ea_version": None, "heartbeat_age_seconds": None}
        _CACHE[key] = (time.monotonic(), result)
        return result


def resolve_files_dir(root: Path) -> str:
    """MT5 ``MQL5/Files`` for this checkout: env, .env, then discovery."""
    import os

    for name in ("TRADE_MCP_FILES_DIR", "FILES_DIR"):
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    try:
        from trade_mcp.config import Config, load_dotenv

        load_dotenv(Path(root) / ".env")
        value = (Config.from_env().files_dir or "").strip()
        if value:
            return value
    except Exception:  # noqa: BLE001 - config is optional here
        pass
    try:
        from trade_mcp.bridge.file import discover_files_dirs

        found = discover_files_dirs()
        return str(found[0]) if found else ""
    except Exception:  # noqa: BLE001
        return ""
