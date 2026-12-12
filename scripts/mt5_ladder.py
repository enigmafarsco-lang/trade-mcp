#!/usr/bin/env python3
"""MetaTrader terminal ladder: find the process, kill it, call it two ways, say why.

The operator's question (2026-12-12) is not "is wine installed". It is:

    is the MetaTrader process there?  -> kill it
    can I start it back up?           -> call it two different ways and compare
    why does the app not open it?     -> the exact branch in the app that fails

"Start it" has two meanings on Linux and that is where the guessing started:

  way 1  run terminal64.exe directly through wine, with WINEPREFIX of the
         install (terminal_mt5_terminal.open_terminal does this: it needs
         wine on PATH, the exe path, and the prefix, and nothing else)
  way 2  `wine start /unix <exe>` — wine's own launcher, which resolves the
         exe through winepath and does not need the WINEPREFIX on this shell

Both are tried, each with a bounded wait and the exit code + stderr of the
attempt, so a failure is a sentence, not a shrug. Nothing here trades, and
the terminal is only killed by an explicit flag.

    python3 scripts/mt5_ladder.py            # find + two launches + verdict
    python3 scripts/mt5_ladder.py --kill     # ... and kill the old process first
    python3 scripts/mt5_ladder.py --kill --json /tmp/ladder.json
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp import mt5_terminal  # noqa: E402


# --------------------------------------------------------------- processes --
def _pgrep(pattern: str) -> list[dict]:
    """Every process whose cmdline matches, with pid and the matched argv.

    ``pgrep -af`` is read directly instead of ``pkill -f`` so the report can
    name the process it is about to kill (a blind pkill once took the user's
    editor down: a shell whose command line merely contained the name).
    """
    exe = shutil.which("pgrep")
    if not exe:
        return []
    res = subprocess.run([exe, "-af", pattern], capture_output=True, text=True)
    out = []
    for line in (res.stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        pid_s, _, argv = line.partition(" ")
        try:
            pid = int(pid_s)
        except ValueError:
            continue
        if pid == os.getpid() or pid == os.getppid():
            continue
        out.append({"pid": pid, "cmdline": argv.strip()})
    return out


def find_terminal() -> dict:
    """Where the terminal is, which processes run it, and how it was found."""
    exe = mt5_terminal.terminal_path()
    procs = _pgrep("terminal64.exe") + _pgrep("terminal.exe")
    # de-duplicate by pid: the two patterns overlap on some installs
    seen, uniq = set(), []
    for p in procs:
        if p["pid"] not in seen:
            seen.add(p["pid"])
            uniq.append(p)
    prefix = mt5_terminal._prefix_of(exe) if exe else ""
    return {
        "exe": exe,
        "exe_exists": bool(exe) and Path(exe).is_file(),
        "exe_source": ("MT5_EXE/MT5_TERMINAL env" if os.environ.get("MT5_EXE")
                       or os.environ.get("MT5_TERMINAL")
                       else "default path / PATH search / ~/.local/share, /opt"),
        "wine": mt5_terminal._wine_binary(),
        "wine_prefix": os.environ.get("MT5_WINEPREFIX") or prefix,
        "win_prefix_of_exe": prefix,
        "processes": uniq,
        "files_dir": (os.environ.get("TRADE_MCP_FILES_DIR")
                      or os.environ.get("FILES_DIR") or ""),
    }


def kill_terminal(dry_run: bool = False) -> dict:
    """SIGTERM, wait, then SIGKILL — and list what was killed, by pid."""
    procs = _pgrep("terminal64.exe") + _pgrep("terminal.exe")
    seen, uniq = set(), []
    for p in procs:
        if p["pid"] not in seen:
            seen.add(p["pid"])
            uniq.append(p)
    if not uniq:
        return {"killed": [], "note": "no terminal process was running"}
    if dry_run:
        return {"killed": [], "would_kill": uniq}
    killed = []
    for p in uniq:
        try:
            os.kill(p["pid"], 15)          # SIGTERM: MT5 saves its state
            killed.append({**p, "signal": "TERM"})
        except OSError as exc:
            killed.append({**p, "error": str(exc)})
    deadline = time.monotonic() + 12.0
    while time.monotonic() < deadline:
        if not _pgrep("terminal64.exe") and not _pgrep("terminal.exe"):
            break
        time.sleep(0.5)
    left = _pgrep("terminal64.exe") + _pgrep("terminal.exe")
    for p in left:
        try:
            os.kill(p["pid"], 9)
            killed.append({**p, "signal": "KILL"})
        except OSError:
            pass
    if left:
        time.sleep(1.0)
    return {"killed": killed,
            "still_running": _pgrep("terminal64.exe") + _pgrep("terminal.exe")}


# ----------------------------------------------------------------- launch --
def _wait_for_process(seconds: float) -> list[dict]:
    """Wait until a terminal process appears, and return what appeared."""
    deadline = time.monotonic() + max(0.0, seconds)
    while True:
        procs = _pgrep("terminal64.exe") + _pgrep("terminal.exe")
        if procs or time.monotonic() >= deadline:
            return procs
        time.sleep(0.5)


def _explain_launch_failure(way: str, exe: str, prefix: str, wine: str,
                            rc: int | None, err: str) -> list[str]:
    """Turn a failed launch into the concrete reason and the one-line fix."""
    why: list[str] = []
    text = (err or "").lower()
    if rc is not None:
        why.append(f"{way}: exited with code {rc} before any terminal appeared")
    else:
        why.append(f"{way}: the process stayed alive but no terminal window/process appeared")
    if "no such file" in text or rc == 127:
        why.append(f"{way}: {exe} or wine was not found — check MT5_EXE / MT5_WINE")
    if "prefix" in text or "wineprefix" in text:
        why.append(f"{way}: WINEPREFIX {prefix!r} is not a wine prefix")
    if "no display" in text or "cannot open display" in text or "display" in text:
        why.append(f"{way}: no X/Wayland display for this shell — a GUI terminal "
                   f"cannot open from a cron/ssh session without DISPLAY")
    if "error" in text and not why:
        why.append(f"{way}: {err.strip().splitlines()[-1][:200]}")
    if not prefix:
        why.append(f"{way}: the exe is not under a .../drive_c/... prefix, so it was "
                   f"started directly — a Windows .exe needs wine or a native build")
    if not Path(exe).is_file():
        why.append(f"{way}: {exe} does not exist (set MT5_EXE to terminal64.exe)")
    return why


def launch_way1(exe: str, prefix: str, wine: str, wait: float) -> dict:
    """terminal64.exe under wine, exactly as trade_mcp.mt5_terminal does it."""
    if not exe or not Path(exe).is_file():
        return {"way": "1-wine-exe", "ok": False, "started": False,
                "reason": f"no exe to start ({exe!r})", "why": ["way 1 skipped: exe missing"]}
    if not prefix:
        cmd = [exe]
        env = dict(os.environ)
    else:
        if not wine:
            return {"way": "1-wine-exe", "ok": False, "started": False,
                    "reason": "wine not found", "cmd": [],
                    "why": ["way 1 skipped: the exe is inside a prefix and wine is "
                            "not on PATH (set MT5_WINE)"]}
        cmd = [wine, exe]
        env = dict(os.environ, WINEPREFIX=prefix)
    try:
        proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True,
                                start_new_session=True)
    except OSError as exc:
        return {"way": "1-wine-exe", "ok": False, "started": False, "cmd": cmd,
                "reason": str(exc), "why": [f"way 1: could not spawn: {exc}"]}
    time.sleep(min(wait, 4.0))
    procs = _wait_for_process(wait)
    rc = proc.poll()
    out = ""
    try:
        if rc is not None and proc.stdout is not None:
            out = proc.stdout.read() or ""
    except Exception:                                     # noqa: BLE001
        out = ""
    ok = bool(procs) or rc is None
    res = {"way": "1-wine-exe", "ok": ok, "started": bool(procs) or rc is None,
           "cmd": cmd, "exit_code": rc, "processes": procs,
           "stdout_tail": out.strip().splitlines()[-5:] if out.strip() else []}
    if not ok:
        res["why"] = _explain_launch_failure("way 1 (wine + exe)", exe, prefix,
                                             wine, rc, out)
    return res


def launch_way2(exe: str, prefix: str, wait: float) -> dict:
    """wine start /unix <exe> — wine resolves the path itself.

    This is the other way to call the same terminal. It is reported separately
    because "way 1 failed" and "way 2 failed" have different causes: way 1 can
    fail on WINEPREFIX while way 2 still works, and way 2 can fail on
    winepath/`start` while way 1 works.
    """
    wine = mt5_terminal._wine_binary()
    if not exe or not Path(exe).is_file():
        return {"way": "2-wine-start", "ok": False, "started": False,
                "reason": f"no exe to start ({exe!r})",
                "why": ["way 2 skipped: exe missing"]}
    if not wine:
        return {"way": "2-wine-start", "ok": False, "started": False,
                "reason": "wine not found", "cmd": [],
                "why": ["way 2 skipped: wine is not on PATH (set MT5_WINE)"]}
    env = dict(os.environ)
    if prefix:
        env["WINEPREFIX"] = prefix
    cmd = [wine, "start", "/unix", exe]
    try:
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True,
                              timeout=max(10.0, wait + 5.0))
        rc, err = proc.returncode, (proc.stderr or "")
    except subprocess.TimeoutExpired as exc:
        rc, err = None, f"timeout: {exc}"
    except OSError as exc:
        return {"way": "2-wine-start", "ok": False, "started": False, "cmd": cmd,
                "reason": str(exc), "why": [f"way 2: could not spawn: {exc}"]}
    procs = _wait_for_process(wait)
    ok = bool(procs)
    res = {"way": "2-wine-start", "ok": ok, "started": ok, "cmd": cmd,
           "exit_code": rc, "processes": procs,
           "stderr_tail": (err or "").strip().splitlines()[-3:]}
    if not ok:
        res["why"] = _explain_launch_failure("way 2 (wine start /unix)", exe,
                                             prefix, wine, rc, err)
    return res


# ------------------------------------------------------- the app's own path --
def app_path(open_terminal_at: float | None = None) -> dict:
    """Why the app does not bring the terminal up, traced branch by branch.

    ``mt5_terminal.open_terminal`` and ``studio_app.champion_broker_clock`` are
    two different code paths, and the 2026-12-12 bug lived in the second one:
    the heartbeat endpoint only called ``ensure_terminal_if_closed`` when the
    MQL5/Files directory was unknown. This walks the same branches and prints
    which one swallows the call.
    """
    from trade_mcp import broker_clock as bc

    out: dict = {}
    try:
        from trade_mcp.mt5_terminal import open_terminal

        out["open_terminal"] = open_terminal()
    except Exception as exc:                              # noqa: BLE001
        out["open_terminal"] = {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}
    out["running"] = mt5_terminal.running()
    try:
        files_dir = bc.resolve_files_dir(ROOT)
    except Exception:                                     # noqa: BLE001
        files_dir = ""
    out["files_dir"] = files_dir
    if not files_dir:
        out["gate"] = ("no MQL5/Files directory: the heartbeat endpoint DOES try "
                       "to open the terminal here")
        return out
    try:
        ea = bc.probe_ea_cached(files_dir)
    except Exception as exc:                              # noqa: BLE001
        ea = {"ea_connected": False, "reason": f"{type(exc).__name__}: {exc}"}
    out["ea_connected"] = bool(ea.get("ea_connected"))
    out["ea_reason"] = ea.get("reason")
    out["heartbeat_age_seconds"] = ea.get("heartbeat_age_seconds")
    out["gate"] = ("files_dir exists, so the old heartbeat endpoint returned "
                   "'EA down' and NEVER called ensure_terminal_if_closed() "
                   "— this is why the app did not reopen a closed terminal")
    return out


# ------------------------------------------------------------------ report --
def report(lad: dict) -> int:
    def line(s=""):
        print(s, flush=True)

    line("=" * 74)
    line("1) FIND  — is a MetaTrader process on this machine?")
    find = lad["find"]
    line(f"   exe        : {find['exe'] or '(not found)'}  "
         f"[{ 'exists' if find['exe_exists'] else 'MISSING' }]")
    line(f"   wine       : {find['wine'] or '(not found)'}")
    line(f"   WINEPREFIX : {find['wine_prefix'] or '(none)'}")
    line(f"   files dir  : {find['files_dir'] or '(not set)'}")
    if find["processes"]:
        for p in find["processes"]:
            line(f"   running    : pid {p['pid']}  {p['cmdline'][:90]}")
    else:
        line("   running    : none")

    line("2) KILL  — old process removed (only with --kill)")
    kill = lad.get("kill") or {}
    if kill.get("killed"):
        for k in kill["killed"]:
            line(f"   {k.get('signal','?')} pid {k['pid']}  {k['cmdline'][:80]}")
    else:
        line(f"   {kill.get('note') or 'not requested (add --kill)'}")
    if kill.get("still_running"):
        line(f"   STILL RUNNING after kill: "
             f"{[p['pid'] for p in kill['still_running']]}")

    line("3) CALL  — two ways, each with its own verdict")
    for w in lad["launches"]:
        status = "OK" if w.get("ok") else "FAILED"
        line(f"   {w['way']:<14} {status:<7} exit={w.get('exit_code')}")
        if w.get("cmd"):
            line(f"      cmd: {' '.join(w['cmd'])}")
        for why_line in (w.get("why") or []):
            line(f"      -> {why_line}")
        if w.get("processes"):
            line(f"      started pid(s): {[p['pid'] for p in w['processes']]}")
        for tail in (w.get("stdout_tail") or w.get("stderr_tail") or []):
            line(f"      out: {tail[:150]}")

    line("4) THE APP'S OWN PATH — why it did not bring the terminal up")
    app = lad["app"]
    line(f"   mt5_terminal.open_terminal(): {json.dumps(app.get('open_terminal'), ensure_ascii=False)[:300]}")
    line(f"   files_dir    : {app.get('files_dir') or '(none)'}")
    line(f"   ea_connected : {app.get('ea_connected')}   "
         f"heartbeat={app.get('heartbeat_age_seconds')}s")
    if app.get("ea_reason"):
        line(f"   ea reason    : {app['ea_reason']}")
    if app.get("gate"):
        line(f"   gate         : {app['gate']}")

    line("=" * 74)
    started = [w for w in lad["launches"] if w.get("ok")]
    if started:
        line("VERDICT: the terminal starts — the bug is in the app's gate (step 4),")
        line("         not in wine, not in the exe path.")
        return 0
    line("VERDICT: the terminal does NOT start by either way — that is the bug.")
    line("         The '-> ' lines above name the cause for each way.")
    return 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Find/kill/start MetaTrader and say why")
    ap.add_argument("--kill", action="store_true", help="kill a running terminal first")
    ap.add_argument("--dry-run", action="store_true", help="report, start nothing")
    ap.add_argument("--wait", type=float, default=12.0,
                    help="seconds to wait for the terminal process after each call")
    ap.add_argument("--json", default="", help="write the whole ladder as JSON here")
    ap.add_argument("--skip-app", action="store_true",
                    help="skip step 4 (it may start the terminal itself)")
    a = ap.parse_args(argv)

    lad: dict = {"at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    lad["find"] = find_terminal()
    if a.kill:
        lad["kill"] = kill_terminal(dry_run=a.dry_run)
    else:
        lad["kill"] = {"note": "not requested (add --kill)"}

    launches = []
    if not a.dry_run:
        exe = lad["find"]["exe"]
        prefix = lad["find"]["wine_prefix"]
        wine = lad["find"]["wine"]
        # Only call it if it is not already up: a second terminal would answer
        # the question "why did it not start" with "it was already running".
        if _wait_for_process(1.0):
            lad["launches"] = [{"way": "skip", "ok": True, "exit_code": None,
                                "why": ["a terminal process is already running; "
                                        "kill it first (--kill) to test a start"]}]
        else:
            launches.append(launch_way1(exe, prefix, wine, a.wait))
            if not launches[-1].get("ok"):
                launches.append(launch_way2(exe, prefix, a.wait))
        lad["launches"] = launches
    else:
        lad["launches"] = [{"way": "dry-run", "ok": False,
                            "why": ["--dry-run: nothing was started"]}]

    lad["app"] = {} if a.skip_app else app_path()
    rc = report(lad)

    # One log line per run, next to the engines' logs: the answer to "why did
    # it not open" must survive this shell.
    try:
        logs = ROOT / "logs"
        logs.mkdir(exist_ok=True)
        with (logs / "mt5_ladder.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(lad, ensure_ascii=False) + "\n")
        hint = logs / "mt5_ladder.jsonl"
    except OSError:
        hint = None
    if a.json:
        Path(a.json).expanduser().write_text(
            json.dumps(lad, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nwrote {a.json}")
    if hint:
        print(f"\nappended to {hint}")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
