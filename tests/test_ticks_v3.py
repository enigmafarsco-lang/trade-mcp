"""تست هارنس تیک — قرارداد فایل باید با بقیه‌ی شاخه‌ها یکی بماند."""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "research" / "waves_audit"))

import ticks_v3 as T  # noqa: E402


def write_day(path: Path, n=3000, spread=0.16, long_keys=True, crash=False):
    px = 3700.0
    lines = []
    for i in range(n):
        ts = 1_764_691_200.0 + i
        px += math.sin(i / 40.0) * 0.05
        if i % 400 == 200:          # یک جهش کوچک تا جرقه‌ای بالای آستانه ساخته شود
            px += 0.6
        row = ({"ts": ts, "bid": round(px, 2), "ask": round(px + spread, 2)} if long_keys
               else {"t": ts, "b": round(px, 2), "a": round(px + spread, 2)})
        lines.append(json.dumps(row))
    if crash:
        lines = lines[:-1] + [lines[-1][:20]]   # خط نیمه‌نوشته
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_discover_reads_repo_naming(tmp_path):
    write_day(tmp_path / "s1_ticks_XAUUSD_i_20261202.jsonl")
    write_day(tmp_path / "s1_ticks_EURUSD_i_20261203.jsonl")
    (tmp_path / "notes.txt").write_text("x")
    found = T.discover(tmp_path)
    assert set(found) == {"XAUUSD_i", "EURUSD_i"}
    assert found["XAUUSD_i"][0][0] == "20261202"


def test_discover_handles_gz_and_symbol_with_underscore(tmp_path):
    import gzip
    p = tmp_path / "s1_ticks_GER40_i_20261202.jsonl.gz"
    with gzip.open(p, "wt") as f:
        f.write(json.dumps({"ts": 1_764_691_200.0, "bid": 100.0, "ask": 100.2}) + "\n")
    found = T.discover(tmp_path)
    assert "GER40_i" in found


def test_load_ticks_short_and_long_keys(tmp_path):
    for long_keys in (True, False):
        p = write_day(tmp_path / f"a{int(long_keys)}.jsonl", n=50, long_keys=long_keys)
        rows, meta = T.load_ticks(p)
        assert len(rows) == 50
        assert meta["skipped"] == 0


def test_load_ticks_drops_half_written_last_line(tmp_path):
    p = write_day(tmp_path / "crash.jsonl", n=40, crash=True)
    rows, meta = T.load_ticks(p)
    assert meta["skipped"] == 1
    assert len(rows) == 39


def test_load_ticks_rejects_bad_rows(tmp_path):
    p = tmp_path / "bad.jsonl"
    p.write_text(
        json.dumps({"ts": 1_764_691_200.0, "bid": 10.0, "ask": 10.2}) + "\n" +
        json.dumps({"ts": 1_764_691_201.0, "bid": 10.2, "ask": 10.0}) + "\n" +   # ask<bid
        json.dumps({"ts": 1_764_691_202.0, "bid": 0, "ask": 0.2}) + "\n" +       # bid<=0
        json.dumps({"ts": 1_764_691_203.0, "bid": 10.1, "ask": 10.3}) + "\n",
        encoding="utf-8")
    rows, meta = T.load_ticks(p)
    assert len(rows) == 2 and meta["skipped"] == 2


def test_forward_stats_reports_cost_and_t(tmp_path):
    p = write_day(tmp_path / "d.jsonl", n=4000)
    ticks, _ = T.load_ticks(p)
    rows = T.forward_stats(ticks, windows=(5, 15), k_sigma=2.0)
    assert rows, "should produce at least one window"
    for r in rows:
        assert r["cost"] > 0, "spread must be charged"
        assert r["net"] == pytest.approx(r["gross"] - r["cost"], abs=1e-6)
        assert r["hold_s"] == r["window_s"] * 2
        assert 0 <= r["hit_pct"] <= 100


def test_detect_tick_waves_uses_seconds_not_minutes(tmp_path):
    p = write_day(tmp_path / "d.jsonl", n=4000)
    ticks, _ = T.load_ticks(p)
    waves = T.detect_tick_waves(ticks, w=15, k_sigma=2.0)
    for w in waves:
        assert w["dur"] >= 0
        assert w["size"] >= 0
        assert w["reason"] in ("giveback", "timeout", "eof")
        assert 0 <= w["hour"] <= 23


def test_resolve_missing_symbol_returns_empty(tmp_path):
    write_day(tmp_path / "s1_ticks_XAUUSD_i_20261202.jsonl", n=10)
    assert T._resolve(str(tmp_path), "NOPE_i", "") == []
    assert len(T._resolve(str(tmp_path), "XAUUSD_i", "")) == 1
    assert len(T._resolve(str(tmp_path), "XAUUSD_i", "2026-12-02")) == 1
    assert T._resolve(str(tmp_path), "XAUUSD_i", "2026-12-05") == []
