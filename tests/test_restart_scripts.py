"""The Studio update ritual must keep its order: stop → stop → pull → start.

The user had to explain this order by hand (2026-12-11): a pull while the old
Studio and the engines are alive leaves the port on the old build and the
engines writing into the old tree. These tests lock the order in the script
text, so a later edit cannot silently swap the steps back.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "scripts"


def _read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def test_restart_all_pulls_then_stops_then_starts_without_options():
    """One command: latest code downloaded, old app stopped, new app started.

    The user's rule (2026-12-11): no switches, no questions, no optional paths.
    The pull comes first so a failed download leaves the running session alive.
    """
    s = _read("restart_all.sh")
    i_pull = s.index('git pull --ff-only --no-rebase origin "$BRANCH"')
    i_studio = s.index('bash "$REPO/scripts/stop_studio.sh"')
    i_engines = s.index('bash "$REPO/scripts/stop_engines.sh"')
    i_deploy = s.index("mql5_deploy_all")
    i_start = s.index('exec bash "$REPO/scripts/restart_studio.sh"')
    # deploy comes after the pull (new sources) and before the start, so the
    # terminal has the files the engines/audit will ask for
    assert i_pull < i_studio < i_engines < i_deploy < i_start
    for step in ("=== 1/4 download the latest code",
                 "=== 2/4 stop the old Studio and the engines",
                 "=== 3/4 put the MT5 scripts where MetaTrader looks",
                 "=== 4/4 start the Studio"):
        assert step in s, step
    # a failed download must not stop anything
    assert "DOWNLOAD FAILED" in s and s.index("exit 1") < i_studio
    # no choices at all: no prompt, no SKIP_* switches, no option loop
    assert "read -r ans" not in s
    assert "SKIP_" not in s
    assert "--dry-run" not in s and "--yes" not in s
    # engines are never started by the script itself; the Studio does it
    assert "--start-engines" not in s and "--start-champion" not in s


def test_stop_engines_uses_the_stop_file_not_a_kill():
    s = _read("stop_engines.sh")
    stop_write = s.index(': >"$d/STOP"')
    kill = s.index("stop_matching_python champions_live_trader 2 1")
    assert stop_write < kill                       # STOP first, SIGKILL only as FORCE
    assert s.count("pkill") == 0                   # never a blind pkill
    # the STOP files are removed again, or the next start exits instantly
    assert 'rm -f champions-offline/live_state*/STOP' in s


def test_process_helpers_only_match_python_processes():
    s = _read("lib_procs.sh")
    assert "/proc/$p/cmdline" in s
    assert "*python*" in s
    # a shell whose command line merely mentions the name must not match
    assert "PPID" in s
    for name in ("stop_studio.sh", "stop_engines.sh", "restart_studio.sh"):
        assert "lib_procs.sh" in _read(name), name


def test_restart_studio_pulls_the_branch_by_name():
    s = _read("restart_studio.sh")
    assert 'git pull --ff-only --no-rebase origin "$BRANCH"' in s
    assert "arena/9bbc2e2a-trade-mcp" in s


def test_dotless_wrappers_exist_because_chat_links_wreck_filenames():
    """'scripts/[audit.sh](http://audit.sh)' is what arrived in the terminal.

    Any "name.ext" inside a chat message can become a markdown link, so the
    commands the user copies are dotless files.
    """
    for name, target in (("audit", "champions_audit.py"),
                         ("restart_all", "restart_all.sh")):
        path = ROOT / name
        assert path.is_file(), name
        text = path.read_text()
        assert target in text
        assert text.startswith("#!")
        # no other file may be needed for the short form to work
        assert "exec bash" in text or "exec \"$PY\"" in text


def test_audit_wrapper_has_a_short_name_and_forwards_the_window():
    s = _read("audit.sh")
    assert "champions_audit.py" in s
    assert 'HOURS="${1:-24}"' in s and 'SYMBOL="${2:-ALL}"' in s
    # the chat used to turn the long python path into champions_[audit.py](...)
    assert "audit.py]" not in s and "](" not in s


def test_runtime_state_is_never_tracked():
    """layout.json/state.json/trader.log are runtime state, not source.

    They were committed once by accident; every pull afterwards died with
    'untracked working tree files would be overwritten by merge' on the user's
    machine because the engine keeps rewriting them.
    """
    import subprocess

    for sub in ("live_state", "live_state_brent", "live_state_btc", "live_state_eth"):
        for name in ("layout.json", "state.json", "trader.log"):
            path = f"champions-offline/{sub}/{name}"
            tracked = subprocess.run(["git", "ls-files", "--error-unmatch", path],
                                     cwd=ROOT.parent, capture_output=True, text=True)
            assert tracked.returncode != 0, f"{path} must not be tracked"
    ignored = (ROOT.parent / ".gitignore").read_text()
    assert "champions-offline/live_state*/" in ignored


def test_gitignore_still_covers_the_whole_repo():
    """4ffa33d replaced the 36-line .gitignore with 8 lines by accident.

    A short .gitignore silently un-ignores dist/, caches, *.log and the runtime
    journal. Keep the real entries and add the two runtime ones.
    """
    text = (ROOT.parent / ".gitignore").read_text()
    for needed in ("__pycache__/", ".venv/", ".pytest_cache/", "logs/", "*.log",
                   "dist/", "build/", ".env"):
        assert needed in text, needed
    assert "champions-offline/live_state*/" in text
    assert "champions-offline/logs/" in text
    assert len(text.splitlines()) > 35


def test_a_stale_stop_file_is_removed_when_nothing_is_running():
    """"0/4 engines, no reason" traced to a STOP file left by an older run.

    stop_engines must clear a leftover STOP when no engine is running: a file
    nobody remembers writing must not gate the whole Studio.
    """
    from pathlib import Path
    text = (Path(__file__).resolve().parents[1] / "scripts" / "stop_engines.sh").read_text()
    assert "was left over from an earlier stop" in text
    assert 'rm -f "$d/STOP"' in text


def test_studio_shutdown_is_bounded_not_five_seconds_per_child():
    """restart_all aborted because the Studio was still alive after 10 s.

    Its SIGTERM handler called supervisor.stop_all(), which waited 5 s PER child
    engine — four engines = 20 s, so the installer's 10 s grace expired while the
    Studio was still politely stopping its children.
    """
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    app = (root / "src" / "trade_mcp" / "studio_app.py").read_text()
    launcher = (root / "scripts" / "run_trading_studio.py").read_text()
    assert "def stop_all(self, timeout: float = 0.0)" in app
    assert "deadline = time.monotonic() + float(timeout)" in app
    assert "stop_all(timeout=4.0)" in launcher
    assert "stop_all(timeout=3.0)" in launcher


def test_a_blocked_studio_reports_what_it_waits_on():
    """"STILL RUNNING" without a reason is not an error message."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    lib = (root / "scripts" / "lib_procs.sh").read_text()
    stop = (root / "scripts" / "stop_studio.sh").read_text()
    restart = (root / "scripts" / "restart_all.sh").read_text()
    assert "why_alive()" in lib
    assert "waiting-on=" in lib
    assert "why_alive" in stop and "What it is waiting on" in stop
    assert "why_alive" in restart
    assert "safe to repeat" in restart


def _free_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _studio_launcher_proc(port: int):
    import subprocess, sys
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    return subprocess.Popen(
        [sys.executable, str(root / "scripts" / "run_trading_studio.py"),
         "--port", str(port), "--host", "127.0.0.1", "--read-only"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=str(root))


def test_studio_leaves_when_asked_instead_of_sitting_in_select():
    """The stop that printed "Shutting down" and then stayed alive.

    2026-12-11: stop_studio.sh logged "Shutting down... (children get 4 s)…"
    while the process kept state=S waiting-on=do_select, and the script printed
    STILL RUNNING. A faulthandler dump showed why: the SIGTERM handler called
    server.shutdown(), which waits for serve_forever() — and serve_forever() is
    the very thread the handler is running on. Self-deadlock. Both signals and
    /api/shutdown must leave within a couple of seconds.
    """
    import json, signal, time, urllib.request

    for sig in (signal.SIGTERM, signal.SIGINT):
        port = _free_port()
        proc = _studio_launcher_proc(port)
        try:
            for _ in range(60):
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1)
                    break
                except Exception:  # noqa: BLE001
                    time.sleep(0.25)
            started = time.monotonic()
            proc.send_signal(sig)
            proc.communicate(timeout=8)
            assert time.monotonic() - started < 8.0
        finally:
            if proc.poll() is None:
                proc.kill()

    port = _free_port()
    proc = _studio_launcher_proc(port)
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1)
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.25)
        started = time.monotonic()
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/shutdown",
                                     data=json.dumps({}).encode(),
                                     headers={"Content-Type": "application/json"},
                                     method="POST")
        urllib.request.urlopen(req, timeout=5).read()
        proc.communicate(timeout=8)
        assert time.monotonic() - started < 8.0
    finally:
        if proc.poll() is None:
            proc.kill()


def test_the_signal_handler_never_calls_server_shutdown():
    """Guard the exact call that deadlocked: it waits for its own thread."""
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "scripts" / "run_trading_studio.py").read_text()
    head, _, tail = src.partition("def _shutdown(")
    handler_body = tail.split("def _hard_exit")[0]
    code_only = "\n".join(ln for ln in handler_body.splitlines()
                          if not ln.strip().startswith("#"))
    assert "server.shutdown()" not in code_only  # the comment explains why not
    assert "_hard_exit()" in handler_body
    assert "os._exit(0)" in tail


def test_the_restart_copies_the_mql5_files_and_says_whether_the_ex5_is_stale(tmp_path):
    """A git pull does not put anything into MetaTrader's folder.

    The operator ran the Scripts copy and saw five inputs while the repo file
    has seven — the checkout was right, the terminal was reading an older file
    (2026-12-11). restart_all must copy the sources into MQL5 and say whether
    the compiled .ex5 is older than the .mq5 it would run.
    """
    import os, subprocess, time
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    files = tmp_path / "MQL5" / "Files"
    files.mkdir(parents=True)
    cmd = f'. "{root}/scripts/lib_mt5_deploy.sh" && mql5_deploy_all "{files}"'
    first = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, check=True).stdout
    scripts = tmp_path / "MQL5" / "Scripts"
    experts = tmp_path / "MQL5" / "Experts"
    assert (scripts / "ExportSymbolsM1.mq5").is_file()
    assert (experts / "TradeMCPFile.mq5").is_file()
    # No wine in this environment: the fallback is stated precisely, not pretended.
    assert "install and it is compiled by the next restart" in first         or "Compile (F7)" in first

    # compiled .ex5 older than the source -> the script must say it is stale
    # and then compile it itself (no "open MetaEditor, press F7" chore).
    ex5 = scripts / "ExportSymbolsM1.ex5"
    ex5.write_bytes(b"x")
    old = time.time() - 3600
    os.utime(ex5, (old, old))
    second = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, check=True).stdout
    assert "up to date in MQL5" in second
    assert "NEWER than the compiled" in second
    assert "recompiling it below" in second

    # a copy that differs is never overwritten silently. A file with no inputs
    # at all is the OLDEST case (the marks test now catches it, 2026-12-12), so
    # a hand-edited copy is simulated with the same inputs plus a marker line.
    src = scripts / "ExportSymbolsM1.mq5"
    src.write_text("// my tuned copy\n"
                   + "\n".join(f"input int a{i};" for i in range(9)) + "\n")
    third = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, check=True).stdout
    assert "DIFFERS from the repo" in third
    assert "to take the repo version" in third
    assert "my tuned copy" in src.read_text()


def test_restart_all_deploys_before_starting():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    script = (root / "scripts" / "restart_all.sh").read_text()
    assert "lib_mt5_deploy.sh" in script
    assert script.index("mql5_deploy_all") < script.index("restart_studio.sh")
    assert "git pull" in script


def _fake_wine(tmp_path):
    """A stand-in for wine that behaves like MetaEditor /compile."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    wine = bindir / "wine"
    wine.write_text(
        '#!/usr/bin/env bash\n'
        'for a in "$@"; do case "$a" in /compile:*) win="${a#/compile:}";; '
        '/log:*) wl="${a#/log:}";; esac; done\n'
        'unix="$WINEPREFIX/drive_c/${win#C:/}"\n'
        '[ -f "$unix" ] || { echo "missing $unix" >&2; exit 2; }\n'
        'printf "ok\\n" > "$WINEPREFIX/drive_c/${wl#C:/}"\n'
        ': > "${unix%.mq5}.ex5"\n'
        'echo "$WINEPREFIX" > "$0.prefix"\n')
    wine.chmod(0o755)
    return bindir


def test_the_script_compiles_the_mq5_through_wine(tmp_path):
    """Compiling is the step that was left as "press F7" for the operator.

    metaeditor64.exe /compile:... needs a Windows path AND the WINEPREFIX that
    owns that C: — passing the path alone compiles into ~/.wine, where the
    terminal never looks and the .ex5 silently lands nowhere.
    """
    import os, subprocess
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    term = tmp_path / "prefix" / "drive_c" / "Program Files" / "MetaTrader 5"
    (term / "MQL5" / "Files").mkdir(parents=True)
    (term / "metaeditor64.exe").write_bytes(b"")
    bindir = _fake_wine(tmp_path)

    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}")
    out = subprocess.run(
        ["bash", "-c",
         f'. "{root}/scripts/lib_mt5_deploy.sh" && mql5_deploy_all "{term}/MQL5/Files"'],
        capture_output=True, text=True, check=True, env=env).stdout
    # either wording of a successful compile is fine; both files must exist
    assert "ExportSymbolsM1.ex5" in out and "compiled" in out
    assert "compiled -> TradeMCPFile.ex5" in out
    assert (term / "MQL5" / "Scripts" / "ExportSymbolsM1.ex5").is_file()
    # the prefix travelled with the command, or the ex5 would land in ~/.wine
    assert (bindir / "wine.prefix").read_text().strip() == str(tmp_path / "prefix")


def test_without_wine_the_script_says_so_instead_of_pretending(tmp_path):
    import os, subprocess
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    term = tmp_path / "prefix" / "drive_c" / "Program Files" / "MetaTrader 5"
    (term / "MQL5" / "Files").mkdir(parents=True)
    (term / "metaeditor64.exe").write_bytes(b"")
    env = dict(os.environ, PATH="/usr/bin:/bin")
    out = subprocess.run(
        ["bash", "-c",
         f'. "{root}/scripts/lib_mt5_deploy.sh" && mql5_deploy_all "{term}/MQL5/Files"'],
        capture_output=True, text=True, check=True, env=env).stdout
    assert "no wine on PATH" in out
    assert not (term / "MQL5" / "Scripts" / "ExportSymbolsM1.ex5").exists()


def test_an_older_copy_in_mt5_is_replaced_and_kept_as_a_backup(tmp_path):
    """Detecting "7 vs 5 inputs" and stopping there left the old file in place.

    Their terminal kept running a 5-input ExportSymbolsM1 while the repo had 7.
    A copy that declares FEWER inputs is older: install the repo version and
    keep the old one as .bak-<stamp>. A copy with the same count may be edited
    by hand and is never touched.
    """
    import os, subprocess
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    term = tmp_path / "prefix" / "drive_c" / "Program Files" / "MetaTrader 5"
    scripts = term / "MQL5" / "Scripts"
    scripts.mkdir(parents=True)
    (term / "MQL5" / "Files").mkdir()
    old = scripts / "ExportSymbolsM1.mq5"
    old.write_text("\n".join(f"input int a{i};" for i in range(5)) + "\n")
    bindir = _fake_wine(tmp_path)
    # the editor sits ONE level above the terminal, like a real wine install
    (term.parent / "metaeditor64.exe").write_bytes(b"")
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}")
    out = subprocess.run(
        ["bash", "-c",
         f'. "{root}/scripts/lib_mt5_deploy.sh" && mql5_deploy_all "{term}/MQL5/Files"'],
        capture_output=True, text=True, check=True, env=env).stdout
    assert "OLD copy" in out or "was OLDER" in out
    text = old.read_text()
    # the repo exporter's inputs (8 since 2026-12-12, when the printed-inputs
    # switch joined InpServerOffsetHours/Auto) — not a literal 7
    repo_src = (root / "champions-offline" / "research" / "champions_upgrade" /
                "ExportSymbolsM1.mq5").read_text()
    assert text.count("\ninput ") == repo_src.count("\ninput ")
    backups = list(scripts.glob("ExportSymbolsM1.mq5.bak-*"))
    assert backups and backups[0].read_text().count("input ") == 5
    assert "compiled -> ExportSymbolsM1.ex5" in out       # and then compiled


def test_a_hand_edited_copy_is_never_overwritten(tmp_path):
    import os, subprocess
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    term = tmp_path / "prefix" / "drive_c" / "Program Files" / "MetaTrader 5"
    scripts = term / "MQL5" / "Scripts"
    scripts.mkdir(parents=True)
    (term / "MQL5" / "Files").mkdir()
    mine = scripts / "ExportSymbolsM1.mq5"
    mine.write_text("// my tuned copy\n" + "\n".join(f"input int a{i};" for i in range(9)) + "\n")
    env = dict(os.environ, PATH="/usr/bin:/bin")
    out = subprocess.run(
        ["bash", "-c",
         f'. "{root}/scripts/lib_mt5_deploy.sh" && mql5_deploy_all "{term}/MQL5/Files"'],
        capture_output=True, text=True, check=True, env=env).stdout
    assert "may be edited by hand: not touching it" in out
    assert "my tuned copy" in mine.read_text()
    assert not list(scripts.glob("ExportSymbolsM1.mq5.bak-*"))


def test_a_silent_first_compile_is_retried_instead_of_asking_for_f7(tmp_path):
    """``compile FAILED (exit 0), no .log written`` is what the user hit at 20:46.

    Wine's first run in a prefix (or an open terminal holding the .ex5) returns
    success with nothing written. Reporting that as "open MetaEditor (F4), F7"
    pushes a chore back to the operator for something the script can retry.
    """
    import os, subprocess
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    term = tmp_path / "prefix" / "drive_c" / "Program Files" / "MetaTrader 5"
    (term / "MQL5" / "Files").mkdir(parents=True)
    (term / "metaeditor64.exe").write_bytes(b"")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    wine = bindir / "wine"
    # first invocation: nothing written, exit 0. second: compiles properly.
    wine.write_text(
        '#!/usr/bin/env bash\n'
        'for a in "$@"; do case "$a" in /compile:*) win="${a#/compile:}";; '
        '/log:*) wl="${a#/log:}";; esac; done\n'
        'unix="$WINEPREFIX/drive_c/${win#C:/}"\n'
        'n=$(cat "$0.count" 2>/dev/null || echo 0); echo $((n+1)) > "$0.count"\n'
        '[ "$n" -ge 1 ] || exit 0\n'
        'printf "ok\\n" > "$WINEPREFIX/drive_c/${wl#C:/}"\n'
        ': > "${unix%.mq5}.ex5"\n')
    wine.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}")
    out = subprocess.run(
        ["bash", "-c",
         f'. "{root}/scripts/lib_mt5_deploy.sh" && mql5_deploy_all "{term}/MQL5/Files"'],
        capture_output=True, text=True, check=True, env=env).stdout
    # Two ways are tried before the operator is told anything: the plain wine
    # call, then `wine start /wait`, then the retry. Whichever produces the .ex5
    # is named in the output; what must never happen is an F7 chore.
    assert ("compiled via wine start /wait" in out
            or "retrying the compile once" in out), out
    # "compiled -> X" and "compiled via wine start /wait -> X" are both a success
    assert "ExportSymbolsM1.ex5" in out and "compiled" in out
    assert "TradeMCPFile.ex5" in out and "compiled" in out
    # the operator is never told to press F7 when the script succeeded
    assert "(F4)" not in out and "Compile (F7)" not in out
    assert (term / "MQL5" / "Scripts" / "ExportSymbolsM1.ex5").is_file()


def test_a_replaced_older_copy_is_compiled_immediately(tmp_path):
    """Replacing the file and printing "open MetaEditor, F7" is half a fix."""
    import os, subprocess
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    term = tmp_path / "prefix" / "drive_c" / "Program Files" / "MetaTrader 5"
    scripts = term / "MQL5" / "Scripts"
    scripts.mkdir(parents=True)
    (term / "MQL5" / "Files").mkdir()
    (scripts / "ExportSymbolsM1.mq5").write_text(
        "\n".join(f"input int a{i};" for i in range(5)) + "\n")
    (term / "metaeditor64.exe").write_bytes(b"")
    bindir = _fake_wine(tmp_path)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}")
    out = subprocess.run(
        ["bash", "-c",
         f'. "{root}/scripts/lib_mt5_deploy.sh" && mql5_deploy_all "{term}/MQL5/Files"'],
        capture_output=True, text=True, check=True, env=env).stdout
    i_replace = out.index("repo version installed")
    i_compile = out.index("compiling it now (no F7 needed)")
    assert i_replace < i_compile
    assert "compiled -> ExportSymbolsM1.ex5" in out


def test_a_build_without_the_offset_inputs_is_treated_as_old(tmp_path):
    """2026-12-12: their dialog had 5 rows and no InpServerOffsetHours.

    Counting only `input` lines made a copy with the two inputs MISSING look
    "edited by hand" instead of older, so the fixed +2h offset stayed out of
    their terminal and the export clock went back to being guessed.
    """
    import subprocess
    from pathlib import Path
    repo = Path(__file__).resolve().parents[1]
    src = repo / "champions-offline" / "research" / "champions_upgrade" / "ExportSymbolsM1.mq5"
    dst_dir = tmp_path / "MQL5" / "Scripts"
    dst_dir.mkdir(parents=True)
    (dst_dir / "ExportSymbolsM1.mq5").write_text(
        "input datetime InpFrom = 0;\n"
        "input datetime InpTo = 0;\n"
        "input int InpDays = 2;\n"
        "input string InpSymbols = \"\";\n"
        "input string InpSuffix = \"_fresh.csv\";\n", encoding="utf-8")
    helpers = (repo / "scripts" / "lib_mt5_deploy.sh").read_text()
    assert "InpServerOffsetHours" in helpers          # the mark exists in the helper
    cmd = (f'. "{repo}/scripts/lib_mt5_deploy.sh"; '
           f'mql5_deploy_all "{tmp_path / "MQL5" / "Files"}"')
    (tmp_path / "MQL5" / "Files").mkdir(parents=True, exist_ok=True)
    out = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True).stdout
    assert "OLDER" in out and "repo version installed" in out
    assert "InpPrintInputs" in (dst_dir / "ExportSymbolsM1.mq5").read_text()
    assert src.read_text().count("\ninput ") == 8      # the exporter's real inputs


def test_wine_output_is_kept_and_a_display_failure_is_named(tmp_path):
    """`exit 0, no .log written` hid the one sentence that explains it.

    On 2026-12-12 the script blamed "MetaTrader is running" while the EA on that
    same terminal had just compiled. The cause was MetaEditor unable to open a
    window; wine said so and the script threw the line away. Now the attempt's
    output is kept, quoted, and a display failure points at DISPLAY/F7 — not at
    closing a terminal that is idle.
    """
    import os, subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    term = tmp_path / "prefix" / "drive_c" / "Program Files" / "MetaTrader 5"
    (term / "MQL5" / "Files").mkdir(parents=True)
    (term / "metaeditor64.exe").write_bytes(b"")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    wine = bindir / "wine"
    wine.write_text('#!/usr/bin/env bash\necho "wine: cannot open display: " >&2\nexit 0\n')
    wine.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}")
    res = subprocess.run(
        ["bash", "-c",
         f'. "{root}/scripts/lib_mt5_deploy.sh" && mql5_deploy_all "{term}/MQL5/Files"'],
        capture_output=True, text=True, env=env)
    out = res.stdout
    assert res.returncode == 1, "a failed compile must not exit 0"
    assert "wine said:" in out and "cannot open display" in out
    assert "could not open a WINDOW" in out
    assert "DISPLAY=" in out
    # the old blanket claim is gone: a terminal that is running is a candidate,
    # never the proven cause (the EA compiled under it in the same run)
    assert "THE CAUSE IS VISIBLE" not in out
    assert "MetaTrader is running" not in out or "CANDIDATE cause" in out


def test_wine_output_mentioning_a_display_without_failing_is_not_the_cause(tmp_path):
    """A progress line that says "display" must not send the operator to DISPLAY."""
    import os, subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    term = tmp_path / "prefix" / "drive_c" / "Program Files" / "MetaTrader 5"
    (term / "MQL5" / "Files").mkdir(parents=True)
    (term / "metaeditor64.exe").write_bytes(b"")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    wine = bindir / "wine"
    wine.write_text('#!/usr/bin/env bash\necho "attach to display server: ok" >&2\nexit 0\n')
    wine.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}")
    out = subprocess.run(
        ["bash", "-c",
         f'. "{root}/scripts/lib_mt5_deploy.sh" && mql5_deploy_all "{term}/MQL5/Files"'],
        capture_output=True, text=True, env=env).stdout
    assert "could not open a WINDOW" not in out


def test_setup_mql5_does_not_tell_you_to_drag_an_uncompiled_script(tmp_path):
    """The instruction is only true when the .ex5 was actually rebuilt.

    "Navigator -> Scripts -> ExportSymbolsM1, the dialog must show EIGHT rows"
    is a lie if compilation failed: the operator drags the OLD .ex5, sees five
    rows, and the export stays shifted (2026-12-12). A failed compile must exit
    non-zero and print what to do instead.
    """
    import os, subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    term = tmp_path / "prefix" / "drive_c" / "Program Files" / "MetaTrader 5"
    (term / "MQL5" / "Files").mkdir(parents=True)
    (term / "metaeditor64.exe").write_bytes(b"")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    wine = bindir / "wine"
    wine.write_text('#!/usr/bin/env bash\necho "wine: cannot open display: " >&2\nexit 0\n')
    wine.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}",
               TRADE_MCP_FILES_DIR=str(term / "MQL5" / "Files"))
    res = subprocess.run(["bash", str(root / "scripts" / "setup_mql5")],
                         capture_output=True, text=True, env=env)
    assert res.returncode == 1, "a failed compile must not exit 0"
    assert "DO NOT drag ExportSymbolsM1 yet" in res.stdout
    assert "Ctrl+F4" in res.stdout
    assert "DISPLAY=:0 bash scripts/setup_mql5" in res.stdout
