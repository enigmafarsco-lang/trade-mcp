"""HTTP + helper coverage for Candle Replay Studio laptop deployment helpers.

Everything here is offline (127.0.0.1 ephemeral ports, temporary tick files);
ORDERS=0 and no MT5 connection is ever used.
"""
from __future__ import annotations

import base64
import gzip
import importlib.util
import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_studio():
    spec = importlib.util.spec_from_file_location(
        "candle_replay_studio_server_test", ROOT / "scripts" / "candle_replay_studio.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def studio_server():
    mod = _load_studio()
    # Simulate "empty home, background scanner still running" (State.loading is True by default).
    mod.State.ticks = None
    mod.State.load_stats = []
    mod.State.source_files = []
    mod.State.max_ticks = 2_000_000
    mod.State.manual_override = False
    mod.State.loading = True
    server = ThreadingHTTPServer(("127.0.0.1", 0), mod.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield mod, base
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _post(url: str, payload: dict, timeout: float = 20.0):
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _get(url: str, timeout: float = 20.0):
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def test_import_history_works_while_background_loading_and_large_body(studio_server):
    """Uploading files by hand must work even before auto-discovery finds anything, and
    multi-megabyte bodies must be drained/read cleanly without BrokenPipe on the client."""
    mod, base = studio_server
    lines = []
    for i in range(50_000):
        px = 2650.0 + ((i % 60) - 30) * 0.05
        lines.append(json.dumps({"ts": 1_700_000_000 + i * 0.5, "bid": round(px, 2), "ask": round(px + 0.2, 2)}))
    text = ("\n".join(lines) + "\n{bad_line\n").encode("utf-8")
    b64 = base64.b64encode(text).decode("ascii")
    assert len(b64) > 3_000_000  # multi-MB payload

    code, j = _post(base + "/api/import-history", {"name": "s1_ticks_XAUUSD_i_20231212.jsonl", "payload_b64": b64, "reset": True})
    assert code == 200
    assert j["ticks"] == 50_000
    assert j["bad_lines"] == 1
    assert mod.State.loading is False and mod.State.manual_override is True

    _, st = _get(base + "/api/status")
    assert st["loaded"] is True and st["loading"] is False and st["ticks"] == 50_000
    assert st["orders"] == 0


def test_import_history_accepts_gz_and_mt5_tsv(studio_server):
    _, base = studio_server
    # MT5 tab-separated export with <DATE> / <TIME> / <BID> / <ASK> header (naive clock labels)
    rows = ['"<DATE>"\t"<TIME>"\t"<BID>"\t"<ASK>"\t"<VOLUME>"']
    for i in range(10):
        rows.append(f"2026.12.17\t09:15:{i:02d}.100\t2650.{10+i}\t2650.{30+i}\t1")
    tsv_bytes = ("\n".join(rows) + "\n").encode("utf-8")
    gz_b64 = base64.b64encode(gzip.compress(tsv_bytes)).decode("ascii")
    code, j = _post(base + "/api/import-history", {"name": "XAUUSD_2026-12-17.csv.gz", "payload_b64": gz_b64, "reset": True})
    assert code == 200 and j["ticks"] == 10


def test_parse_history_text_formats():
    mod = _load_studio()
    csv_txt = "time,bid,ask\n1760000000,2000.0,2000.2\n1760000001,2000.3,2000.5\n"
    ticks, bad = mod._parse_history_text(csv_txt, "day.csv")
    assert len(ticks) == 2 and bad == 0
    with pytest.raises(ValueError, match="jsonl.gz"):
        mod._parse_history_text("ts,open,high,low,close\n1,2,3,2,2.5\n", "foo.candles.json")


def test_only_extra_tick_dirs_discovery(tmp_path):
    from trade_mcp.candle_replay import discover_local_tick_files

    chosen = tmp_path / "chosen" / "XAUUSD_i"
    chosen.mkdir(parents=True)
    target = chosen / "2026-12-17.jsonl.gz"
    with gzip.open(target, "wt", encoding="utf-8") as fh:
        fh.write('{"ts":1700000000,"bid":2000,"ask":2000.2}\n')
    # A file elsewhere on disk (normal home location) that must NOT be scanned with only_extra_dirs=True.
    home_logs = tmp_path / "trade-mcp-live" / "logs"
    home_logs.mkdir(parents=True)
    other = home_logs / "s1_ticks_XAUUSD_i_20261218.jsonl"
    other.write_text('{"ts":1700000000,"bid":1,"ask":1.2}\n', encoding="utf-8")

    found_only = discover_local_tick_files(
        home=tmp_path, extra_dirs=[chosen.parent], only_extra_dirs=True
    )
    # Also passing the XAUUSD_i folder directly must work even when filenames have no "xau" in them.
    found_direct = discover_local_tick_files(home=tmp_path, extra_dirs=[chosen], only_extra_dirs=True)
    assert target.resolve() in found_direct
    assert target.resolve() in found_only
    assert other.resolve() not in found_only


def test_timeframe_matrix_cfar_settings_echo_and_trades():
    from trade_mcp.candle_replay import Tick, timeframe_matrix

    # Oscillating mid price so MA(5) and MA(25) cross repeatedly -> trades > 0.
    ticks = []
    import math
    for i in range(12_000):
        mid = 2650.0 + 2.5 * math.sin(i / 35.0)
        ts = 1_700_000_000 + i * 0.25
        ticks.append(Tick(ts, round(mid - 0.05, 5), round(mid + 0.05, 5)))

    cfar_raw = {
        "ct_enabled": True, "cfar_trade_enabled": True, "cross_mode": True,
        "ma_period": 5, "ma_exit_period": 25, "direction_lookback_ticks": 4,
        "cfar_window": 50, "cfar_guard": 5, "cfar_alpha": 3.0,
        "lot": 0.01, "usd_per_price_unit_per_lot": 100, "commission_round_turn_per_lot": 0,
        "cfar_diff_threshold": 0, "stop_loss_usd": None,
        "ma_dir_align_entry": False, "ma_dir_oppose_entry": False,
    }
    mod = _load_studio()
    parsed_cfar = mod._parse_settings(cfar_raw)
    out = timeframe_matrix(ticks, seconds=60, cfar_trade_enabled=True, cross_mode=False, tick_enabled=False, cfar_settings=parsed_cfar)
    assert out["cfar_tick_mode"] is True
    assert out["replay_settings"]["cfar_enabled"] is True
    rs_cf = out["replay_settings"]["cfar_settings"]
    assert rs_cf is not None and rs_cf["ma_period"] == 5 and rs_cf["ma_exit_period"] == 25
    assert out["streams"]["cfar"] is not None
    assert out["streams"]["tick"] is None
    assert out["streams"]["cfar"]["trades"] > 0
    assert all(t.get("stream") == "cfar" for t in out["variants"][0]["trades"])


def test_discovery_defaults_to_xauusd_only_excludes_ger40_nas100_xagusd(tmp_path):
    from trade_mcp.candle_replay import discover_local_tick_files, load_local_tick_files

    logs = tmp_path / "trade-mcp-live" / "logs"
    logs.mkdir(parents=True)
    xau = logs / "s1_ticks_XAUUSD_i_20261126.jsonl"
    xau.write_text('{"ts":1795610000,"bid":4000.1,"ask":4000.35}\n{"ts":1795610001,"bid":4000.2,"ask":4000.45}\n', encoding="utf-8")
    others = [
        ("s1_ticks_GER40_i_20261126.jsonl", 19000.0),
        ("s1_ticks_NAS100_i_20261126.jsonl", 23000.0),
        ("s1_ticks_US500_i_20261126.jsonl", 6000.0),
        ("s1_ticks_XAGUSD_i_20261126.jsonl", 48.0),
    ]
    for name, px in others:
        (logs / name).write_text(f'{{"ts":1795610000,"bid":{px},"ask":{px + 2}}}\n', encoding="utf-8")

    found = discover_local_tick_files(home=tmp_path)
    assert [p.name for p in found] == [xau.name]
    loaded = load_local_tick_files(found)
    assert all(t.bid < 5000 for t in loaded) and len(loaded) == 2

    # Explicit --tick-file via loader or symbol="all" can still load others if requested deliberately.
    all_found = discover_local_tick_files(home=tmp_path, symbol=None)
    assert len(all_found) == 5


def test_combined_max_ticks_raises_instead_of_silently_dropping_days(tmp_path):
    from trade_mcp.candle_replay import load_local_tick_files

    paths = []
    for d in range(3):
        fp = tmp_path / f"XAUUSD_i_2026-11-{25 + d}.jsonl"
        fp.write_text(
            "\n".join(json.dumps({"ts": 1795610000 + d * 1000 + i, "bid": 4000 + i * 0.1, "ask": 4000.3 + i * 0.1}) for i in range(40)) + "\n",
            encoding="utf-8",
        )
        paths.append(fp)
    with pytest.raises(ValueError, match="safety limit"):
        load_local_tick_files(paths, max_ticks=100)


def test_settings_save_list_load_roundtrip(studio_server, tmp_path):
    """«ذخیرهٔ ستینگ» و «بازیابی»: فایل روی دیسک سرور ذخیره و دوباره خوانده می‌شود."""
    mod, base = studio_server
    mod.State.settings_dir = tmp_path / "settings"
    bundle = {
        "saved_at": 1.0,
        "engine": "scalp",
        "scalp": {"gap_abs": 0.6, "min_gap_abs": 0.5, "clear_bars": 3,
                  "exit_modes": ["tick_ma2_turn", "stop"],
                  "tick_ma1_n": 860, "tick_ma2_n": 2500, "sl_atr": 6.0},
        "settings": {"timeframe": "M1"},
    }
    status, saved = _post(base + "/api/settings/save",
                          {"name": "candle-settings-2026-12-30-101112.json", "settings": bundle})
    assert status == 200 and saved["ok"]
    assert Path(saved["path"]).is_file()
    assert Path(saved["path"]).parent == (tmp_path / "settings").resolve()

    listed = json.loads(urllib.request.urlopen(base + "/api/settings/list", timeout=20).read())
    assert [f["name"] for f in listed["files"]] == ["candle-settings-2026-12-30-101112.json"]

    status, loaded = _post(base + "/api/settings/load", {"name": "candle-settings-2026-12-30-101112.json"})
    assert status == 200
    assert loaded["settings"]["scalp"]["tick_ma1_n"] == 860
    assert loaded["settings"]["scalp"]["exit_modes"] == ["tick_ma2_turn", "stop"]


def test_settings_save_rejects_path_traversal_and_missing_files(studio_server, tmp_path):
    mod, base = studio_server
    mod.State.settings_dir = tmp_path / "settings"
    with pytest.raises(urllib.error.HTTPError) as err:
        _post(base + "/api/settings/save", {"name": "../evil.json", "settings": {"a": 1}})
    assert err.value.code == 400
    with pytest.raises(urllib.error.HTTPError) as err2:
        _post(base + "/api/settings/load", {"name": "nope.json"})
    assert err2.value.code == 404


def test_native_dialog_command_prefers_zenity_then_kdialog(monkeypatch):
    mod = _load_studio()
    only = {"zenity": "/usr/bin/zenity"}
    monkeypatch.setattr(mod.shutil, "which", lambda name: only.get(name))
    save_cmd, how = mod._dialog_command("save", Path("/home/u/s.json"))
    assert how == "zenity" and "--save" in save_cmd and "/home/u/s.json" in " ".join(save_cmd)
    open_cmd, how2 = mod._dialog_command("open", Path("/home/u/s.json"))
    assert how2 == "zenity" and "--file-filter=JSON | *.json" in open_cmd

    monkeypatch.setattr(mod.shutil, "which", lambda name: "/usr/bin/kdialog" if name == "kdialog" else None)
    save_cmd2, how3 = mod._dialog_command("save", Path("/home/u/s.json"))
    assert how3 == "kdialog" and save_cmd2[:2] == ["kdialog", "--getsavefilename"]
    open_cmd2, how4 = mod._dialog_command("open", Path("/home/u/s.json"))
    assert how4 == "kdialog" and open_cmd2[1] == "--getopenfilename"

    monkeypatch.setattr(mod.shutil, "which", lambda name: None)
    monkeypatch.setitem(mod.sys.modules, "tkinter", None)  # Tk نصب نیست
    assert mod._dialog_command("save", Path("/home/u/s.json")) == (None, "none")


def test_dialog_is_not_attempted_without_a_gui(monkeypatch):
    mod = _load_studio()
    for var in ("DISPLAY", "WAYLAND_DISPLAY", "CANDLE_DIALOG"):
        monkeypatch.delenv(var, raising=False)
    if mod.sys.platform in ("win32", "darwin"):
        pytest.skip("desktop platform opens its own dialog")
    out = mod._native_file_dialog("save", Path("/tmp/x.json"))
    assert out["ok"] is False and out["error"] == "no-dialog"


def test_save_dialog_writes_the_exact_file_the_window_picked(studio_server, tmp_path, monkeypatch):
    mod, base = studio_server
    mod.State.settings_dir = tmp_path / "settings"
    picked = tmp_path / "Desktop" / "my-settings.json"
    monkeypatch.setattr(mod, "_native_file_dialog",
                        lambda kind, suggested: {"ok": True, "how": "zenity", "path": str(picked)})
    status, res = _post(base + "/api/settings/save-dialog",
                        {"settings": {"engine": "scalp", "scalp": {"tick_ma2_n": 2500}}})
    assert status == 200 and res["ok"] and res["how"] == "zenity"
    assert Path(res["path"]) == picked and picked.is_file()
    saved = json.loads(picked.read_text(encoding="utf-8"))
    assert saved["engine"] == "scalp" and saved["scalp"]["tick_ma2_n"] == 2500

    # بدون پسوند json هم اضافه می‌شود
    monkeypatch.setattr(mod, "_native_file_dialog",
                        lambda kind, suggested: {"ok": True, "how": "tk", "path": str(tmp_path / "plain")})
    status2, res2 = _post(base + "/api/settings/save-dialog", {"settings": {"a": 1}})
    assert status2 == 200 and res2["path"].endswith("plain.json")


def test_open_dialog_returns_what_the_user_picked(studio_server, tmp_path, monkeypatch):
    mod, base = studio_server
    target = tmp_path / "Documents" / "test2.json"
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps({"settings": {"engine": "scalp", "scalp": {"tick_ma1_n": 860}}}),
                      encoding="utf-8")
    monkeypatch.setattr(mod, "_native_file_dialog",
                        lambda kind, suggested: {"ok": True, "how": "zenity", "path": str(target)})
    status, res = _post(base + "/api/settings/open-dialog", {})
    assert status == 200 and res["ok"] and res["path"] == str(target)
    assert res["settings"]["settings"]["scalp"]["tick_ma1_n"] == 860


def test_cancelled_dialog_is_reported_as_cancelled_not_as_an_error(studio_server, monkeypatch):
    mod, base = studio_server
    monkeypatch.setattr(mod, "_native_file_dialog",
                        lambda kind, suggested: {"ok": False, "how": "zenity", "cancelled": True})
    status, res = _post(base + "/api/settings/save-dialog", {"settings": {"a": 1}})
    assert status == 200 and res["ok"] is False and res["cancelled"] is True


def test_version_endpoint_reports_commit_and_dialog_tool(studio_server, monkeypatch):
    mod, base = studio_server
    mod.State.commit = "abc1234"
    monkeypatch.setattr(mod.shutil, "which", lambda name: "/usr/bin/zenity" if name == "zenity" else None)
    got = json.loads(urllib.request.urlopen(base + "/api/version", timeout=20).read())
    assert got["commit"] == "abc1234"
    assert got["dialog_tool"] == "zenity"
    assert got["settings_dir"].endswith("candle-replay-settings")


def test_dialog_failure_reports_the_reason_to_the_page(monkeypatch):
    """اگر پنجرهٔ سیستم باز نشد، صفحه باید علت را ببیند (نه سکوت)."""
    mod = _load_studio()
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.delenv("CANDLE_DIALOG", raising=False)
    if mod.sys.platform in ("win32", "darwin"):
        pytest.skip("desktop platform opens its own dialog")
    out = mod._native_file_dialog("save", Path("/tmp/x.json"))
    assert out["detail"], "علت نبودن پنجره باید برگردد"
    monkeypatch.setitem(mod.sys.modules, "tkinter", None)
    monkeypatch.setattr(mod.shutil, "which", lambda name: None)
    monkeypatch.setenv("CANDLE_DIALOG", "1")
    out2 = mod._native_file_dialog("save", Path("/tmp/x.json"))
    assert out2["error"] == "no-dialog" and "zenity" in out2["detail"]


def test_zenity_save_retries_without_optional_flags_instead_of_giving_up(monkeypatch):
    """اگر نسخهٔ zenity گزینه‌ای را نپذیرفت، پنجره باید باز بماند (نسخهٔ ساده‌تر) نه سقوط بی‌صدا."""
    mod = _load_studio()
    monkeypatch.setattr(mod.shutil, "which", lambda name: "/usr/bin/zenity" if name == "zenity" else None)
    attempts = mod._dialog_attempts("save", Path("/home/u/candle-settings-x.json"))
    assert len(attempts) >= 3
    assert attempts[0][0][:4] == ["zenity", "--file-selection", "--save", "--confirm-overwrite"]
    assert "--confirm-overwrite" not in attempts[1][0]
    assert "--save" not in attempts[2][0]
    assert all(how == "zenity" for _, how in attempts)


def test_save_dialog_falls_back_to_the_next_zenity_variant(studio_server, tmp_path, monkeypatch):
    mod, base = studio_server
    mod.State.settings_dir = tmp_path / "settings"
    calls = []

    class _Proc:
        def __init__(self, code, out, err):
            self.returncode, self.stdout, self.stderr = code, out, err

    picked = tmp_path / "chosen" / "candle-settings-1.json"

    def fake_run(cmd, **kw):
        calls.append(cmd)
        if "--confirm-overwrite" in cmd:  # نسخهٔ اول با خطای گزینه
            return _Proc(1, "", "unknown option --confirm-overwrite")
        return _Proc(0, str(picked) + "\n", "")

    monkeypatch.setattr(mod.shutil, "which", lambda name: "/usr/bin/zenity" if name == "zenity" else None)
    monkeypatch.setattr(mod, "_dialog_env_ok", lambda: True)
    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    status, res = _post(base + "/api/settings/save-dialog", {"settings": {"scalp": {"tick_ma1_n": 860}}})
    assert status == 200 and res["ok"] and res["how"] == "zenity"
    assert len(calls) == 2 and Path(res["path"]) == picked
    assert json.loads(picked.read_text(encoding="utf-8"))["scalp"]["tick_ma1_n"] == 860


def test_a_window_the_user_closes_is_cancelled_not_an_error(studio_server, monkeypatch):
    mod, base = studio_server

    class _Proc:
        returncode, stdout, stderr = 1, "", ""

    monkeypatch.setattr(mod.shutil, "which", lambda name: "/usr/bin/zenity" if name == "zenity" else None)
    monkeypatch.setattr(mod, "_dialog_env_ok", lambda: True)
    monkeypatch.setattr(mod.subprocess, "run", lambda cmd, **kw: _Proc())
    status, res = _post(base + "/api/settings/save-dialog", {"settings": {"a": 1}})
    assert status == 200 and res["cancelled"] is True and res["ok"] is False
