"""Offline tests for fast History month/day tree indexing of downloaded XAUUSD_duka months.

Verifies:
- Listing on app open reads ZERO tick file contents (works in milliseconds even with
  unreadable dummy .jsonl.gz files, and never moves user files to other/).
- Ticking days/months loads only those days from disk (UTC order, dedup, seam flags,
  ORDERS=0 untouched), and max_ticks protects RAM without corrupting prior ticks.
"""
from __future__ import annotations

import gzip
import importlib.util
import json
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_studio():
    spec = importlib.util.spec_from_file_location(
        "candle_replay_studio_hist_test", ROOT / "scripts" / "candle_replay_studio.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def _write_day(folder: Path, name: str, ts0: int, n: int = 40, step: int = 1) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / name
    text = "".join(
        f'{{"ts":{ts0 + i * step},"bid":{4000 + (i % 10) * 0.1:.2f},"ask":{4000.4 + (i % 10) * 0.1:.2f}}}\n'
        for i in range(n)
    )
    with gzip.open(p, "wt", encoding="utf-8") as fh:
        fh.write(text)
    return p


def _post(base: str, path: str, payload: dict):
    req = urllib.request.Request(
        base + path,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


@pytest.fixture()
def hist_env(tmp_path):
    mod = _load_studio()
    home = tmp_path / "home"
    home.mkdir()
    # Dec 2025 + Jan 2026 + Oct 2026 downloaded month layout (both dash & underscore folder styles).
    oct_f = home / "xau_m2026-10" / "XAUUSD_duka"
    t_oct1 = 1791676800  # 2026-10-01 00:00:00 UTC
    t_oct2 = t_oct1 + 86400
    t_nov1 = 1793491200  # 2026-11-01 00:00:00 UTC
    f1 = _write_day(oct_f, "XAUUSD_duka_2026-10-01.jsonl.gz", t_oct1, 50)
    f2 = _write_day(oct_f, "XAUUSD_duka_2026-10-02.jsonl.gz", t_oct2, 60)
    # Week/month gap: Nov 1 is >72h after Oct 2 end -> seam continuous=False
    f3 = _write_day(oct_f, "XAUUSD_duka_2026-11-01.jsonl.gz", t_nov1, 20)
    # Decoy non-tick files that MUST be ignored by filename scan (and never moved to other/):
    (oct_f / "XAUUSD_2026_w40.csv.gz").write_bytes(gzip.compress(b"timestamp,ask,bid\n1,2,1\n"))
    (oct_f / "XAUUSD_duka_2026-10-03.candles.json").write_text('{"candles":[1]}', encoding="utf-8")
    # Raw cache dir that must NOT be indexed:
    cache_d = home / "xau_duka_cache" / "weekly"
    cache_d.mkdir(parents=True)
    (cache_d / "XAUUSD_2026_w40.csv.gz").write_bytes(gzip.compress(b"a,b,c\n"))
    # Dashed folder containing month subfolder directly under label XAUUSD_duka, plus a corrupt gz file:
    corrupt = oct_f / "XAUUSD_duka_2026-10-31.jsonl.gz"
    corrupt.write_bytes(b"\x1f\x8b broken gzip payload - never opened at startup!")

    mod.State.days_dir = home / "candle-replay-days"
    mod.State.home_dir = home
    mod.State.tick_dirs = []
    mod.State.history_paths = {}
    mod.State.ticks = None
    mod.State.seams = []
    mod.State.max_ticks = 2_000_000
    mod.State.manual_override = False
    mod.State.loading = False

    server = ThreadingHTTPServer(("127.0.0.1", 0), mod.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield mod, base, home, (f1, f2, f3), t_oct1, t_oct2
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_listing_is_instant_and_never_reads_gz_or_moves_files(hist_env):
    mod, base, home, files, _t1, _t2 = hist_env
    oct_folder = files[0].parent
    before_bytes = {p.name: p.read_bytes() for p in oct_folder.iterdir() if p.is_file()}

    t0 = time.perf_counter()
    for _ in range(10):
        code, j = _post(base, "/api/history", {})
        assert code == 200
    elapsed_ms = (time.perf_counter() - t0) * 1000 / 10

    assert elapsed_ms < 100, f"history listing too slow: {elapsed_ms:.1f} ms per call"
    ext_entries = [e for e in j["entries"] if e.get("ext")]
    dates = sorted(e["date"] for e in ext_entries)
    # Corrupt .jsonl.gz also appears in index purely from filename (proof listing never gunzips!):
    assert dates == ["2026-10-01", "2026-10-02", "2026-10-31", "2026-11-01"]
    assert all(e["doc"] == 0 and e["ticks"] is None for e in ext_entries)
    assert all(e["tag"] == "XAUUSD_duka" for e in ext_entries)
    # Decoy csv.gz, candles.json, and raw cache files were not indexed:
    assert not any("w40" in str(e["label"]) for e in j["entries"])
    # Files in downloaded folder were NOT moved to other/ or modified:
    after_names = sorted(p.name for p in oct_folder.iterdir() if p.is_file())
    assert sorted(after_names) == sorted(before_bytes.keys())
    for name, data in before_bytes.items():
        assert (oct_folder / name).read_bytes() == data


def test_loading_only_selected_days_from_tree(hist_env):
    mod, base, home, files, t_oct1, t_oct2 = hist_env
    code, j = _post(base, "/api/history", {})
    assert code == 200
    by_date = {e["date"]: e for e in j["entries"] if e.get("ext")}

    # Select Oct 2 then Oct 1 (out of order on purpose -> server sorts chronologically) + Nov 1 seam:
    items = [
        {"file": by_date["2026-10-02"]["file"], "doc": 0},
        {"file": by_date["2026-11-01"]["file"], "doc": 0},
        {"file": by_date["2026-10-01"]["file"], "doc": 0},
    ]
    code, res = _post(base, "/api/history/load", {"items": items, "seam_max_gap_s": 72 * 3600})
    assert code == 200, res
    assert res["ticks"] == 50 + 60 + 20 == 130
    assert mod.State.ticks is not None and len(mod.State.ticks) == 130
    assert mod.State.ticks[0].ts >= t_oct1 and mod.State.ticks[-1].ts < t_oct1 + 32 * 86400
    assert mod.State.manual_override is True
    assert mod.State.loading is False
    # One seam entry between parts; gap Oct->Nov (>72h) is non-continuous:
    seams = res["seams"]
    assert len(seams) == 2 and seams[1]["continuous"] is False

    # Only Oct 1 selected on second load -> replaces selection cleanly:
    code, res2 = _post(base, "/api/history/load", {"items": [{"file": by_date["2026-10-01"]["file"], "doc": 0}]})
    assert code == 200 and res2["ticks"] == 50
    assert res2["seams"] == [] and len(mod.State.ticks) == 50

    # Corrupt .jsonl.gz entry selected alone -> clean 400 Persian error, prior State.ticks preserved:
    code, err = _post(base, "/api/history/load", {"items": [{"file": by_date["2026-10-31"]["file"], "doc": 0}]})
    assert code == 400 and "error" in err
    assert len(mod.State.ticks) == 50

    # Arbitrary un-indexed path traversal is refused:
    code, err2 = _post(base, "/api/history/load", {"items": [{"file": "../../etc/passwd", "doc": 0}]})
    assert code == 400 and len(mod.State.ticks) == 50


def test_max_ticks_cap_stops_before_overloading_ram(hist_env):
    mod, base, home, files, t1, _t2 = hist_env
    code, j = _post(base, "/api/history", {})
    ext = {e["date"]: e for e in j["entries"] if e.get("ext")}
    # Pre-existing state must survive failed oversized request:
    mod.State.ticks = [mod.Tick(t1, 4000.0, 4000.5)]
    mod.State.max_ticks = 80  # smaller than 50 + 60
    code, err = _post(base, "/api/history/load", {
        "items": [{"file": ext["2026-10-01"]["file"], "doc": 0}, {"file": ext["2026-10-02"]["file"], "doc": 0}]
    })
    assert code == 400 and "--max-ticks" in err["error"] and "80" in err["error"]
    assert mod.State.ticks is not None and len(mod.State.ticks) == 1


def test_tick_dirs_and_default_1s_data_are_indexed_without_duplicates(tmp_path):
    mod = _load_studio()
    home = tmp_path
    d1 = home / "custom_dl" / "XAUUSD_duka"
    _write_day(d1, "XAUUSD_duka_2026-05-04.jsonl.gz", 1777843200, 10)
    # Same folder passed twice in --tick-dir -> must not duplicate entries:
    entries, roots, pmap = mod.scan_external_history(home, [home / "custom_dl", home / "custom_dl"])
    assert len(entries) == 1 and entries[0]["date"] == "2026-05-04" and len(pmap) == 1
    assert len(roots) == 1


def test_help_button_is_below_tab_row_and_css_wraps():
    html = (ROOT / "src" / "trade_mcp" / "web" / "candle_replay.html").read_text(encoding="utf-8")
    assert ".tabs{display:flex;flex-wrap:wrap;" in html
    first_row_open = html.index('<div class="tabs">')
    first_row_close = html.index("</div>", first_row_open)
    first_row = html[first_row_open:first_row_close]
    assert 'data-tab="paneHelp"' not in first_row
    # paneVarSd was removed upstream (fa14 fb294ed: Variance/SD tab removed,
    # MA3 period moved into Cross tab); the stale assertion is dropped here.

    second_row_open = html.index('<div class="tabs" style="margin-top:-2px">', first_row_close)
    second_row_close = html.index("</div>", second_row_open)
    second_row = html[second_row_open:second_row_close]
    assert 'data-tab="paneHelp"' in second_row and "توضیحات" in second_row
    assert 'data-tab="paneCfarTr"' in second_row


def test_idle_hint_reported_when_history_months_are_ready(hist_env):
    mod, base, _home, _files, t1, _t2 = hist_env
    mod.State.loading = False
    mod.State.ticks = None
    mod.State.idle_hint = "فهرست آماده است"
    req = urllib.request.Request(base + "/api/status")
    st = json.loads(urllib.request.urlopen(req, timeout=10).read().decode("utf-8"))
    assert st["loading"] is False and st["loaded"] is False and st["idle_hint"] == "فهرست آماده است" and st["orders"] == 0


def test_history_load_reports_real_content_range_and_name_mismatch(hist_env):
    """تاریخ باید از محتوای تیک‌ها خوانده شود، نه از نام فایل: «برج ۱۰ انتخاب کردم، ۱۲ از کجا آمد؟»."""
    mod, base, home, files, t_oct1, _t2 = hist_env
    oct_f = files[0].parent
    t_nov4 = 1793491200 + 3 * 86400  # 2026-11-04
    _write_day(oct_f, "XAUUSD_duka_2026-10-05.jsonl.gz", t_nov4, 7)
    code, j = _post(base, "/api/history", {})
    assert code == 200
    by_date = {e["date"]: e for e in j["entries"] if e.get("ext")}
    code, res = _post(base, "/api/history/load",
                      {"items": [{"file": by_date["2026-10-05"]["file"], "doc": 0}]})
    assert code == 200, res
    # نام فایل ۲۰۲۶-۱۰-۰۵ است ولی محتوا نوامبر است:
    assert res["from"] == "2026-11-04" and res["to"] == "2026-11-04"
    assert res["mismatched_parts"] == 1
    detail = res["parts_detail"][0]
    assert detail["name_day"] == "2026-10-05"
    assert detail["from"] == "2026-11-04" and detail["mismatch"] is True
    assert res["first_ts"] == t_nov4 and res["last_ts"] == t_nov4 + 6

    # فایلِ درست‌نام: بدون هشدار
    code, res2 = _post(base, "/api/history/load",
                       {"items": [{"file": by_date["2026-10-01"]["file"], "doc": 0}]})
    assert code == 200 and res2["mismatched_parts"] == 0
    import datetime as _dt
    _oct1 = _dt.datetime.fromtimestamp(t_oct1, _dt.timezone.utc).strftime("%Y-%m-%d")
    assert res2["from"] == _oct1
    assert res2["parts_detail"][0]["mismatch"] is False


def test_ohlc_candle_csv_is_refused_instead_of_read_as_ticks():
    """باگ: chart_1m.csv.gz (open/high/low/close) به‌جای تیک خوانده می‌شد ⇒ bid=open، ask=high."""
    mod = _load_studio()
    text = (
        "minute_ts,open,high,low,close,ticks,gs_close,ma1_close,ma2_close\n"
        "1788220800,4452.715,4454.285,4446.58,4446.915,58,0.0,0.0,0.0\n"
    )
    with pytest.raises(ValueError) as exc:
        mod._parse_history_text(text, "chart_1m.csv.gz", max_ticks=1000)
    msg = str(exc.value)
    assert "OHLC" in msg and "ticks.csv.gz" in msg


def test_real_tick_csv_formats_still_import():
    mod = _load_studio()
    mt5 = (
        "<DATE>\t<TIME>\t<BID>\t<ASK>\n"
        "2026.11.02\t02:50:01\t4000.10\t4000.40\n"
        "2026.11.02\t02:50:02\t4000.12\t4000.42\n"
    )
    flat = "ts,bid,ask\n1793574001,4000.1,4000.4\n1793574002,4000.2,4000.5\n"
    assert len(mod._parse_history_text(mt5, "ticks.csv", max_ticks=100)[0]) == 2
    assert len(mod._parse_history_text(flat, "t.csv", max_ticks=100)[0]) == 2
