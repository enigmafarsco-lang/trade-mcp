from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import download_mt5_days as dl  # noqa: E402

DAY_ISO = "2026-11-25"
DAY_TS = 1795600000.0  # inside DAY_ISO (chart clock, arbitrary)


def _write_recorder(logs: Path) -> list[dict]:
    logs.mkdir(parents=True, exist_ok=True)
    rows = [{"ts": DAY_TS + i, "bid": 100.0 + i, "ask": 100.5 + i} for i in range(5)]
    path = logs / f"s1_ticks_XAUUSD_i_{DAY_ISO.replace('-', '')}.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    return rows


def _write_seed(seeds: Path) -> list[dict]:
    seeds.mkdir(parents=True, exist_ok=True)
    rows = [{"ts": DAY_TS - 7200.0 + i, "bid": 90.0 + i, "ask": 90.5 + i} for i in range(5)]
    path = seeds / f"XAUUSD_i_{DAY_ISO}.jsonl.gz"
    with gzip.open(path, "wt", encoding="utf-8") as stream:
        stream.write("\n".join(json.dumps(r) for r in rows))
    return rows


def _run(tmp_path: Path, monkeypatch, extra: list[str]) -> tuple[int, Path]:
    logs = tmp_path / "logs"
    seeds = tmp_path / "seed"
    out = tmp_path / "out"
    argv = [
        "download_mt5_days.py",
        "--symbols", "XAUUSD_i",
        "--from", DAY_ISO,
        "--to", DAY_ISO,
        "--logs-dir", str(logs),
        "--seed-dir", str(seeds),
        "--out-dir", str(out),
        *extra,
    ]
    monkeypatch.setattr(sys, "argv", argv)
    code = dl.main()
    return code, out / "XAUUSD_i" / f"XAUUSD_i_{DAY_ISO}.jsonl.gz"


def _read_rows(path: Path) -> list[dict]:
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


def test_recorder_wins_over_seed(tmp_path, monkeypatch):
    """Same day in both sources: the recorder (chart clock) must be used."""
    recorder_rows = _write_recorder(tmp_path / "logs")
    _write_seed(tmp_path / "seed")
    code, out_gz = _run(tmp_path, monkeypatch, [])
    assert code == 0
    assert _read_rows(out_gz) == recorder_rows


def test_seed_only_day_is_shifted_to_chart_clock(tmp_path, monkeypatch):
    """Archive stamps are UTC: default shift +7200 s must be applied."""
    seed_rows = _write_seed(tmp_path / "seed")
    code, out_gz = _run(tmp_path, monkeypatch, [])
    assert code == 0
    rows = _read_rows(out_gz)
    assert [r["ts"] for r in rows] == [r["ts"] + 7200.0 for r in seed_rows]
    assert [r["bid"] for r in rows] == [r["bid"] for r in seed_rows]


def test_seed_shift_zero_keeps_archive_stamps(tmp_path, monkeypatch):
    """--seed-shift-seconds 0 opts out of the clock shift."""
    seed_rows = _write_seed(tmp_path / "seed")
    code, out_gz = _run(tmp_path, monkeypatch, ["--seed-shift-seconds", "0"])
    assert code == 0
    assert _read_rows(out_gz) == seed_rows
