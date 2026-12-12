#!/usr/bin/env python3
"""Read the EA's own files and say, field by field, whether a ping can be built.

The Studio header said ``clocks: ... | بروکر نامعلوم UTC?`` while the same run
said ``EA: connected 1.02`` (2026-12-12). Two different questions were being
answered by one green line: "status.json is fresh" and "a ping round-trip
returned server_epoch". The second one can fail alone, and its cause is in two
files: ``status.json`` (the heartbeat) and ``out/<id>.json`` (the answer).

This prints them, then runs one real ping and shows the raw answer, so the
reason is visible instead of guessed:

    find the newest status.json under the terminal's MQL5/Files
    show which fields matter (version, alive, server_epoch, updated_at)
    send a ping, show {ok, data, error} exactly as the EA wrote it
    say which of the four failure modes it is

    python3 scripts/ea_dump.py                 # find Files, dump, ping
    python3 scripts/ea_dump.py --files-dir /path/to/MQL5/Files
    python3 scripts/ea_dump.py --no-ping       # files only, no request written
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp.bridge.file import discover_files_dirs  # noqa: E402


def terminal_install() -> dict:
    """The running terminal's own install dir, read from its process.

    ``/proc/<pid>/exe`` (or ``cwd``) is the ground truth: the running
    ``terminal64.exe`` lives in .../MetaTrader 5/, so that directory's
    ``MQL5/Files`` and ``terminal64.exe`` are the ones in use — no search
    needed (2026-12-12: the operator pasted exactly this listing and asked
    whether it can be understood from the process).
    """
    out: dict = {"pid": None, "install": None, "exe": None, "data_dir": None}
    try:
        pids = subprocess.run(["pgrep", "-f", "terminal64.exe|terminal.exe"],
                              capture_output=True, text=True).stdout.split()
    except OSError:
        return out
    for raw in pids:
        if not raw.isdigit():
            continue
        pid = int(raw)
        if pid in (os.getpid(), os.getppid()):
            continue
        link = Path(f"/proc/{pid}/exe")
        try:
            exe = Path(os.readlink(link))
        except OSError:
            exe = None
        install = exe.parent if exe and exe.name.lower().startswith("terminal") else None
        if install is None:
            try:
                cwd = Path(os.readlink(f"/proc/{pid}/cwd"))
                install = cwd if (cwd / "terminal64.exe").is_file() else None
            except OSError:
                install = None
        if install is not None:
            out.update({"pid": pid, "install": str(install),
                        "exe": str(exe) if exe else None,
                        "data_dir": str(install / "MQL5" / "Files")})
            break
    return out

KEYS = ("ea", "version", "alive", "updated_at", "updated_local", "server_epoch",
        "server_offset_seconds", "symbol", "timeframe", "terminal_connected",
        "trade_allowed", "ea_trading_allowed", "build", "requests", "errors")


def _iso(ts) -> str:
    try:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError, OverflowError):
        return "?"


def read_json(path: Path) -> tuple[dict | None, str]:
    """(parsed, raw-or-error). A half-written file is reported, not hidden."""
    try:
        raw = path.read_text(encoding="utf-8-sig", errors="replace").strip()
    except OSError as exc:
        return None, f"cannot read: {exc}"
    if not raw:
        return None, "empty file (the EA truncates before it writes)"
    try:
        return json.loads(raw), raw
    except json.JSONDecodeError as exc:
        return None, f"not valid JSON ({exc}); first 120 chars: {raw[:120]!r}"


def newest_status(files_dir: Path) -> Path | None:
    """status.json of the EA folder, or the newest one anywhere below Files."""
    direct = files_dir / "trade-mcp" / "status.json"
    if direct.is_file():
        return direct
    hits = sorted(files_dir.glob("**/status.json"), key=lambda p: p.stat().st_mtime,
                  reverse=True)
    return hits[0] if hits else None


def dump(files_dir: Path) -> dict:
    out: dict = {"files_dir": str(files_dir)}
    st = newest_status(files_dir)
    out["status_path"] = str(st) if st else None
    if not st:
        out["status"] = None
        out["why"] = ("no status.json anywhere under Files: the EA (TradeMCPFile) "
                      "is not attached to a chart, or it was removed")
        return out
    data, raw = read_json(st)
    out["status_raw_tail"] = raw[-160:]
    out["status"] = data
    out["status_fields"] = {k: (data or {}).get(k) for k in KEYS}
    out["status_age_seconds"] = round(time.time() - st.stat().st_mtime, 1)
    if data and data.get("server_epoch"):
        out["server_epoch_utc"] = _iso(data["server_epoch"])
        off = float(data.get("server_epoch") or 0) - time.time()
        out["server_offset_measured_hours"] = round(off / 3600.0, 2)
    return out


def ping(files_dir: Path) -> dict:
    """One real ping, and the EA's answer exactly as written.

    The answer file is judged by whether the EA *wrote* it, not by whether it
    is still there: ``FileBridge.request`` sweeps ``out/`` when it starts, so a
    healthy round-trip can delete the very file we wanted to show. The first
    version of this dump therefore printed "NO answer file" next to a real
    ``{'pong': True, …}`` answer (2026-12-12) — a contradiction in one screen.
    """
    from trade_mcp.bridge.file import FileBridge

    br = FileBridge(files_dir, timeout=8.0)
    res: dict = {"ok": False}
    try:
        br.ensure_dirs()
    except Exception as exc:                                # noqa: BLE001
        return {"ok": False, "error": f"cannot prepare folders: {exc}"}
    answer = None
    try:
        answer = br.request("ping") or {}
        res["ok"] = True
        res["answer"] = answer
    except Exception as exc:                                # noqa: BLE001
        res["error"] = f"{type(exc).__name__}: {exc}"
    req_id = br._last_id
    res["request_id"] = req_id
    res["answered"] = bool(answer)
    if req_id:
        res["answer_path"] = str(files_dir / "trade-mcp" / "out" / f"{req_id}.json")
    if answer:
        res["answer_ok_flag"] = True
        if "server_epoch" not in answer and "epoch" not in answer:
            res["answer_no_epoch"] = True
    else:
        res["answer_missing"] = ("the EA never answered this id: it is not "
                                 "draining in/ (not on a chart, or the "
                                 "timer is not running)")
    return res


def verdict(d: dict, p: dict | None) -> list[str]:
    lines: list[str] = []
    st = d.get("status")
    if st is None:
        return [f"status.json: {d.get('why')}"]
    age = d.get("status_age_seconds")
    if age is None or age > 8.0:      # 0.0 is FRESH, not missing
        lines.append(f"status.json is {age}s old -> the EA stopped writing "
                     f"(terminal closed / EA removed)")
    else:
        lines.append(f"status.json is fresh ({age}s old) -> the EA is alive and "
                     f"writing; anything missing below is a field/build problem")
    if st.get("alive") is False:
        lines.append("status.json says alive=false -> the EA was stopped (OnDeinit)")
    if not st.get("server_epoch"):
        lines.append("status.json has NO server_epoch -> the EA build is older than "
                     "v1.02, so the broker clock cannot be measured: the Studio "
                     "must print 'نامعلوم', and that is honest")
    if p is not None:
        if p.get("answered") and p.get("answer"):
            a = p["answer"]
            off = a.get("server_offset_seconds")
            if off is not None:
                lines.append(f"the ping itself carries the broker offset: "
                             f"{float(off) / 3600.0:+.2f}h (server_time "
                             f"{a.get('server_time')!r} vs utc_time {a.get('utc_time')!r}) "
                             f"-> the Studio header should show this, not 'نامعلوم'")
        if p.get("answer_missing"):
            lines.append("ping has NO answer file -> the EA is not reading in/ "
                         "(attach TradeMCPFile to a chart, Algo Trading ON)")
        elif p.get("answer_ok_flag") is False:
            lines.append(f"the EA answered ping with an error: {p.get('answer_error')}")
        a = p.get("answer") or {}
        if a and not a.get("server_epoch") and not a.get("epoch"):
            lines.append("ping answered but carries no epoch/server_epoch -> old "
                         "EA build; recompile TradeMCPFile and re-attach it")
        if a.get("pong"):
            lines.append("ping answered with pong=true and an epoch -> the bridge is "
                         "healthy; a missing broker clock is a build/field problem")
    return lines


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Dump the EA heartbeat and one ping")
    ap.add_argument("--files-dir", default="", help="MQL5/Files (auto-discovered if empty)")
    ap.add_argument("--no-ping", action="store_true", help="do not write a request")
    ap.add_argument("--json", default="", help="write the whole dump here")
    a = ap.parse_args(argv)

    fd = Path(a.files_dir).expanduser() if a.files_dir else None
    inst = terminal_install()
    if inst.get("install"):
        print(f"terminal    : pid {inst['pid']}  {inst['exe']}")
        print(f"install dir : {inst['install']}")
    if fd is None or not fd.is_dir():
        if inst.get("data_dir") and Path(inst["data_dir"]).is_dir():
            fd = Path(inst["data_dir"])
            print(f"files dir   : {fd}  (from the running terminal, not a search)")
        else:
            found = discover_files_dirs()
            if not found:
                print("no MQL5/Files found — set TRADE_MCP_FILES_DIR or --files-dir")
                if inst.get("install"):
                    print(f"the running terminal's install has no MQL5/Files: "
                          f"{inst['install']}")
                return 2
            fd = found[0]
            print(f"files dir   : {fd}  (discovered)")
    d = dump(fd)
    print(f"status.json: {d.get('status_path')}")
    print(f"  age      : {d.get('status_age_seconds')}s")
    for k, v in (d.get("status_fields") or {}).items():
        print(f"  {k:22}: {v!r}")
    if d.get("server_epoch_utc"):
        print(f"  server_epoch as UTC   : {d['server_epoch_utc']} "
              f"(+{d.get('server_offset_measured_hours')}h vs host)")

    p = None
    if not a.no_ping:
        p = ping(fd)
        print("\nping:")
        print(f"  request : {p.get('request_id')}")
        print(f"  answer  : {p.get('answer')}")
        if p.get("answer_raw_tail"):
            print(f"  raw tail: {p['answer_raw_tail']!r}")
        if p.get("error"):
            print(f"  error   : {p['error']}")

    print("\nverdict:")
    for line in verdict(d, p):
        print(f"  - {line}")
    if a.json:
        Path(a.json).expanduser().write_text(
            json.dumps({"dump": d, "ping": p}, ensure_ascii=False, indent=1),
            encoding="utf-8")
        print(f"\nwrote {a.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
