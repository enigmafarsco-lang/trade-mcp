import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("fx_backwards_check", ROOT / "scripts" / "fx_backwards_check.py")
fx = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = fx
_spec.loader.exec_module(fx)

BASE = 1798934400  # a whole-minute boundary


def _tape(path: Path, rows) -> Path:
    with path.open("w", encoding="utf-8") as out:
        for row in rows:
            out.write(json.dumps(row) + "\n")
    return path


def _quote(ts, **extra):
    return {"ts": ts, "bid": 150.0, "ask": 150.01, **extra}


def test_one_stale_burst_is_one_cut_but_several_backwards_steps(tmp_path, capsys):
    rows = [_quote(BASE + 10 * i) for i in range(100)]              # normal up to BASE+990
    rows += [_quote(BASE + 800 + 0.5 * k) for k in range(6)]        # stale burst, ~190 s back
    rows += [_quote(BASE + 1000 + 10 * i) for i in range(20)]       # back to normal
    path = _tape(tmp_path / "s1_ticks_USDJPY_i_20261201.jsonl", rows)
    assert fx.main(["check", str(path)]) == 0
    out = capsys.readouterr().out
    assert "segment cuts 1" in out
    assert "backwards steps vs highest so far 6" in out
    assert "warm-up after cuts blocks about 16 min" in out


def test_overlapping_warmups_are_counted_once():
    # [0, 960) and [60, 1020) merge into 1020 s; [5000, 5960) adds 960 s
    assert fx._blocked_seconds([0.0, 60.0, 5000.0]) == 1020 + 960
    assert fx._blocked_seconds([]) == 0.0


def test_tagged_rows_are_excluded_unless_asked_for(tmp_path, capsys):
    rows = [_quote(BASE + 10 * i) for i in range(10)]
    rows += [_quote(BASE + 5000, ts_basis="mt5_chart", received_ts_utc=1.0)]
    rows += [_quote(BASE + 4000, ts_basis="mt5_chart", received_ts_utc=1.0)]  # a backwards tagged row
    path = _tape(tmp_path / "t.jsonl", rows)
    fx.main(["check", str(path)])
    assert "rows 10 " in capsys.readouterr().out
    fx.main(["check", "--all", str(path)])
    assert "segment cuts 1" in capsys.readouterr().out


def test_bad_arguments_and_missing_file_exit_2(tmp_path):
    assert fx.main(["check"]) == 2
    assert fx.main(["check", str(tmp_path / "missing.jsonl")]) == 2
