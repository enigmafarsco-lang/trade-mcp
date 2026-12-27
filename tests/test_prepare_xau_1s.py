"""Unit tests for scripts/prepare_xau_1s.py (offline fixtures, no git/network needed)."""
from __future__ import annotations

import gzip
import importlib.util
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("prepare_xau_1s", ROOT / "scripts" / "prepare_xau_1s.py")
mod = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
_spec.loader.exec_module(mod)


def _write_weekly(path: Path, rows: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as gz:
        gz.write("timestamp,ask,bid,ask_volume,bid_volume\n")
        for r in rows:
            gz.write(r + "\n")


def test_week_filenames_for_full_365d_range():
    out = mod.week_filenames_for_dates(date(2025, 12, 21), date(2026, 12, 20))
    assert out[2025] == ["XAUUSD_2025_w51.csv.gz", "XAUUSD_2025_w52.csv.gz", "XAUUSD_2025_w53.csv.gz"]
    assert out[2026][0] == "XAUUSD_2026_w01.csv.gz" and out[2026][-1] == "XAUUSD_2026_w51.csv.gz"
    assert len(out[2026]) == 51


def test_convert_duka_last_tick_per_second_no_invented_seconds(tmp_path):
    src = tmp_path / "XAUUSD_2025_w51.csv.gz"
    rows = [
        # Out-of-range Dec 20 must not be written when first_day=Dec 21.
        "2025-12-20 12:00:00.100,4000.50,4000.00,1,1",
        # Dec 21 second 0: two quotes in same second -> keep LAST (bid=4001.2).
        "2025-12-21 00:00:00.100,4000.60,4000.10,1,1",
        "2025-12-21 00:00:00.900,4001.70,4001.20,1,1",
        # Second 1 has NO quote -> must NOT invent one!
        # Second 2: valid quote.
        "2025-12-21 00:00:02.500,4002.10,4001.80,1,1",
        # Invalid crossed/bad quote should be skipped:
        "2025-12-21 00:00:03.100,100.0,4005.0,1,1",
    ]
    _write_weekly(src, rows)
    out = tmp_path / "out"
    res = mod.convert_duka_files([src], date(2025, 12, 21), date(2025, 12, 21), out, "XAUUSD_duka", 1)
    assert res["days_written"] == 1 and res["rows"] == 2
    day_file = out / "XAUUSD_duka_2025-12-21.jsonl.gz"
    with gzip.open(day_file, "rt", encoding="utf-8") as fh:
        loaded = [json.loads(line) for line in fh.read().splitlines()]
    assert len(loaded) == 2
    assert loaded[0]["bid"] == 4001.2 and loaded[0]["ask"] == 4001.7
    assert loaded[1]["ts"] == loaded[0]["ts"] + 2
    assert not (out / "XAUUSD_duka_2025-12-20.jsonl.gz").exists()

    # Studio's loader reads them cleanly and ignores non-gold files in same folder.
    (out / "s1_ticks_GER40_i_20251221.jsonl").write_text('{"ts":1766275200,"bid":20000,"ask":20001}\n', encoding="utf-8")
    if str(ROOT / "src") not in sys.path:
        sys.path.insert(0, str(ROOT / "src"))
    from trade_mcp.candle_replay import discover_local_tick_files, load_local_tick_files
    found = discover_local_tick_files(home=tmp_path, extra_dirs=[out], only_extra_dirs=True)
    ticks = load_local_tick_files(found)
    assert len(ticks) == 2 and all(t.bid < 5000 for t in ticks)


def test_csv_dir_converter_accepts_iso_and_datetime_strings(tmp_path):
    csv_path = tmp_path / "sample.csv"
    csv_path.write_text(
        "timestamp,bid,ask\n2026-01-05T10:00:00Z,4000.0,4000.3\n2026-01-05T10:00:00.900Z,4000.2,4000.5\n2026-01-05T10:00:05Z,4001.0,4001.2\n",
        encoding="utf-8",
    )
    res = mod.convert_csv_folder(tmp_path, date(2026, 1, 5), date(2026, 1, 5), tmp_path / "out", "XAUUSD_duka")
    assert res["days_written"] == 1 and res["rows"] == 2


def test_fetch_duka_weeks_http_cache_and_offline(tmp_path):
    payload = gzip.compress(b"timestamp,ask,bid,ask_volume,bid_volume\n2026-10-30 00:00:00.000,4000.30,4000.00,1,1\n")
    # Real git blob sha1 over gzipped file bytes
    import hashlib
    sha = hashlib.sha1(b"blob " + str(len(payload)).encode() + b"\0" + payload).hexdigest()
    calls = []

    def fake_fetch(url):
        calls.append(url)
        if "/git/trees/" in url:
            return json.dumps({"tree": [{"path": "data/tick/XAUUSD_2026_w44.csv.gz", "type": "blob", "sha": sha, "size": len(payload)}]}).encode()
        assert "/git/blobs/" + sha in url, url
        return payload

    found = mod.fetch_duka_weeks(date(2026, 10, 31), date(2026, 10, 31), tmp_path / "cache", offline=False, fetcher=fake_fetch)
    assert len(found) == 1 and found[0].is_file()
    assert (found[0].parent / "XAUUSD_2026_w44.csv.gz.meta.json").is_file()

    # Second online call must only read the 1 tiny tree listing, not re-download blobs:
    calls.clear()
    found2 = mod.fetch_duka_weeks(date(2026, 10, 31), date(2026, 10, 31), tmp_path / "cache", offline=False, fetcher=fake_fetch)
    assert found2 == found and all("/git/trees/" in c for c in calls)

    # Offline run works from cache only:
    found3 = mod.fetch_duka_weeks(date(2026, 10, 31), date(2026, 10, 31), tmp_path / "cache", offline=True, fetcher=fake_fetch)
    assert found3 == found
