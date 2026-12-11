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


def test_restart_all_runs_stop_then_pull_then_start():
    s = _read("restart_all.sh")
    i_studio = s.index('run bash "$REPO/scripts/stop_studio.sh"')
    i_engines = s.index('bash "$REPO/scripts/stop_engines.sh"')
    i_pull = s.index('git pull --ff-only --no-rebase origin "$BRANCH"')
    i_start = s.index('exec bash "$REPO/scripts/restart_studio.sh"')
    assert i_studio < i_engines < i_pull < i_start
    # the four steps are labelled so the user can see which one is running
    for label in ("=== 1/4 stop the Studio", "=== 2/4 stop the engines",
                  "=== 3/4 download the new code", "=== 4/4 start the Studio"):
        assert label in s
    # the ritual passes no engine flag: starting them is the Studio's own job
    # now (it auto-starts all four once the EA answers), so an update never
    # decides which symbols trade.
    assert "--start-champion" not in s and "--start-engines" not in s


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
