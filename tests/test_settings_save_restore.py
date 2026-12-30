"""«ذخیرهٔ ستینگ» / «بارگذاری ستینگ» — پنجرهٔ مسیر + فایل، و ستینگ موتور اسکالپ.

قراردادهایی که این تست‌ها قفل می‌کنند:

1. پنجرهٔ ذخیره/بازیابی مسیر (پوشه/فایل/آدرس http) و نام فایل می‌گیرد؛ نام فایل
   نمی‌تواند از پوشه بیرون بزند (``../../etc/passwd`` ⇒ ``passwd.json``).
2. فایل ذخیره‌شده هم ستینگ موتور اسکالپ را دارد (``scalp.fields`` + ``scalp.settings``)
   و هم ستینگ تب تیک را؛ بارگذاری هر دو را به پنل خودش برمی‌گرداند — نه ستینگ
   موتور دیگر.
3. فایل‌های قدیمی (``{"saved_at":…, "settings": {...}}``) و presetهای مخزن مثل قبل
   بارگذاری می‌شوند.

همه‌چیز آفلاین است (127.0.0.1 روی پورت موقت، پوشهٔ موقت)؛ ORDERS=0.
"""
from __future__ import annotations

import importlib.util
import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HTML = ROOT / "src" / "trade_mcp" / "web" / "candle_replay.html"


def _load_studio():
    spec = importlib.util.spec_from_file_location(
        "candle_replay_studio_settings_test", ROOT / "scripts" / "candle_replay_studio.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def studio_server():
    mod = _load_studio()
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
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:  # keep the error body so tests can assert on it
        return exc.code, json.loads(exc.read().decode("utf-8") or "{}")


# ---------------------------------------------------------------- helpers


def test_settings_file_name_cannot_escape_the_folder():
    mod = _load_studio()
    assert mod.settings_file_name("../../etc/passwd") == "passwd.json"
    assert mod.settings_file_name("/tmp/evil/x") == "x.json"
    assert mod.settings_file_name("scalp settings") == "scalp settings.json"
    assert mod.settings_file_name("already.JSON") == "already.JSON"
    assert mod.settings_file_name("") == mod.SETTINGS_DEFAULT_NAME


def test_resolve_settings_path_expands_home_and_repo_relative():
    mod = _load_studio()
    repo_rel = mod.resolve_settings_path("presets")
    assert repo_rel == (ROOT / "presets").resolve()
    assert mod.resolve_settings_path("") == (ROOT / "presets").resolve()
    assert mod.resolve_settings_path("~/xau_settings").parts[-1] == "xau_settings"


def test_read_settings_text_reads_local_file(tmp_path):
    mod = _load_studio()
    target = tmp_path / "s.json"
    target.write_text('{"scalp": {"fields": {"scGapAbs": "1.4"}}}', encoding="utf-8")
    text, shown = mod.read_settings_text(str(target))
    assert json.loads(text)["scalp"]["fields"]["scGapAbs"] == "1.4"
    assert shown == str(target)
    with pytest.raises(FileNotFoundError):
        mod.read_settings_text(str(tmp_path / "nope.json"))


def test_read_settings_text_accepts_http_url(tmp_path):
    mod = _load_studio()
    doc = tmp_path / "remote.json"
    doc.write_text('{"active_engine": "scalp_ema_colour", "scalp": {"enabled": true}}', encoding="utf-8")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - stdlib naming
            body = doc.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # keep test output clean
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/remote.json"
        text, shown = mod.read_settings_text(url)
        assert shown == url
        assert json.loads(text)["scalp"]["enabled"] is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


# ---------------------------------------------------------------- endpoints


def test_save_load_list_round_trip(studio_server, tmp_path):
    _, base = studio_server
    folder = tmp_path / "sets"
    payload = {
        "saved_at": 1_798_000_000,
        "app": "trade-mcp-candle-replay",
        "active_engine": "scalp_ema_colour",
        "settings": {"lot": 0.01, "tick_enabled": False},
        "scalp": {
            "enabled": True,
            "fields": {"scGapAbs": "3.35", "scClear": "5", "scOneLeg": True},
            "settings": {"gap_abs": 3.35, "clear_bars": 5, "one_per_leg": True},
        },
    }
    code, saved = _post(base + "/api/settings/save", {"path": str(folder), "name": "scalp-run1", "payload": payload})
    assert code == 200 and saved["ok"] is True
    target = folder / "scalp-run1.json"
    assert Path(saved["path"]) == target and target.is_file()

    on_disk = json.loads(target.read_text(encoding="utf-8"))
    assert on_disk["active_engine"] == "scalp_ema_colour"
    assert on_disk["scalp"]["fields"]["scGapAbs"] == "3.35"      # ستینگ اسکالپ ذخیره شد
    assert on_disk["settings"]["lot"] == 0.01                     # ستینگ تب تیک هم هست

    code, loaded = _post(base + "/api/settings/load", {"path": str(target)})
    assert code == 200
    assert loaded["payload"]["scalp"]["fields"]["scClear"] == "5"
    assert loaded["payload"]["settings"]["lot"] == 0.01

    code, listed = _post(base + "/api/settings/list", {"path": str(folder)})
    assert code == 200 and [f["name"] for f in listed["files"]] == ["scalp-run1.json"]


def test_save_refuses_silent_overwrite_and_load_missing_file(studio_server, tmp_path):
    _, base = studio_server
    folder = tmp_path / "sets"
    body = {"path": str(folder), "name": "keep", "payload": {"scalp": {"enabled": True}}}
    assert _post(base + "/api/settings/save", body)[0] == 200
    code, refused = _post(base + "/api/settings/save", {**body, "overwrite": False})
    assert code == 409 and refused["ok"] is False and "keep.json" in refused["error"]

    code, missing = _post(base + "/api/settings/load", {"path": str(folder / "ghost.json")})
    assert code == 404 and missing["ok"] is False


def test_save_rejects_payload_that_is_not_an_object(studio_server, tmp_path):
    _, base = studio_server
    code, err = _post(base + "/api/settings/save", {"path": str(tmp_path), "name": "x", "payload": [1, 2, 3]})
    assert code == 400 and "payload" in err["error"]


# ---------------------------------------------------------------- page contract


def _html() -> str:
    return HTML.read_text(encoding="utf-8")


def test_page_has_a_file_manager_dialog_for_save_and_open():
    """پنجرهٔ ستینگ باید مثل منوی File هر برنامه باشد: مکان‌های سریع، breadcrumb،
    فهرست پوشه/فایل، تازه‌سازی و بالا/پایین رفتن — نه یک فیلد متنی خالی."""
    html = _html()
    for marker in ('id="settingsDialog"', 'id="setPath"', 'id="setName"', 'id="setPrimary"',
                   'id="setDownload"', 'id="setFilePick"', 'id="setNote"',
                   'id="setUp"', 'id="setReload"', 'id="setGo"', 'id="setAllFiles"',
                   'id="setCrumbs"', 'id="setPlaces"', 'id="setRecent"', 'id="setFiles"',
                   'id="setNative"', 'id="setSelInfo"'):
        assert marker in html, marker
    # هر دو دکمهٔ تب «توضیحات» همین پنجره را باز می‌کنند (نه prompt و نه input مخفی مستقیم)
    assert "on('saveSettings','onclick',()=>settingsDialogShow('save'))" in html
    assert "on('restoreSettings','onclick',()=>settingsDialogShow('load'))" in html
    for api in ("/api/settings/browse", "/api/settings/save", "/api/settings/load"):
        assert api in html, api
    # فایل‌گشتی واقعی: پوشه‌ها هم لیست می‌شوند و دابل‌کلیک باز/ذخیره می‌کند
    assert "data-dir=\"1\"" in html and "folder click navigates" not in html
    assert "پنجرهٔ سیستم" in html  # showSaveFilePicker/showOpenFilePicker
    assert "showSaveFilePicker" in html and "showOpenFilePicker" in html


def test_scalp_panel_is_saved_through_its_own_bridge():
    """پنل اسکالپ در یک IIFE جداست؛ ستینگش باید از پل window ذخیره/بازیابی شود."""
    html = _html()
    assert "window.scalpSettingsSnapshot=function()" in html
    assert "window.scalpSettingsApply=function(snap)" in html
    assert "window.scalpSettingsRerun=function()" in html
    assert "document.querySelectorAll('#paneScalp input,#paneScalp select,#paneScalp textarea')" in html
    # اسکریپت اصلی نباید مستقیم به توابع خصوصی آن IIFE وابسته باشد
    save_block = html[html.index("function buildSettingsFile()"):html.index("function applySettingsFile(")]
    assert "settingsPayload()" not in save_block


def test_scalp_payload_covers_the_engine_parameters():
    """نگاشت کلیدهای موتور به شناسهٔ فیلدها باید همهٔ پارامترهای مؤثر را داشته باشد."""
    html = _html()
    for key in ("gap_abs", "min_gap_abs", "clear_bars", "sl_atr", "rr", "one_per_leg",
                "gap_avg_bars", "gap_above_avg", "max_dist_abs", "tangle_atr", "cross_lookback"):
        assert f"{key}:" in html, key
    assert "SCALP_EXIT_IDS" in html and "scExitColour:'colour'" in html


def test_spike_toggle_survives_the_missing_ctFieldsSpk_container():
    """باگ واقعی: ctFieldsSpk در HTML نیست و toggleCtFieldsSpk هنگام بارگذاری ستینگ می‌ترکید
    و بقیهٔ ستینگ‌ها نیمه‌کاره می‌ماند (ستینگ اشتباه روی پنل)."""
    html = _html()
    start = html.index("function toggleCtFieldsSpk()")
    body = html[start:html.index("\n", start)]
    assert "$('ctFieldsSpk').style" not in body
    assert "if(sw&&box)" in body
    assert 'id="ctFieldsSpk"' not in html  # هنوز در HTML نیست؛ تابع باید تحملش کند


# ---------------------------------------------------------------- folder browser


def test_browse_lists_folders_files_and_quick_places(tmp_path):
    mod = _load_studio()
    (tmp_path / "older").mkdir()
    (tmp_path / "sub dir").mkdir()
    (tmp_path / "b.json").write_text("{}", encoding="utf-8")
    (tmp_path / "a.json").write_text("{}", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")

    res = mod.browse_settings_dir(str(tmp_path))
    assert res["ok"] is True and res["exists"] is True
    assert [d["name"] for d in res["dirs"]] == ["older", "sub dir"]      # پوشه‌ها اول و مرتب
    assert {f["name"] for f in res["files"]} == {"a.json", "b.json"}     # فقط JSON
    assert res["parent"] == str(tmp_path.parent)
    assert any(p["label"].startswith("ستینگ‌های مخزن") for p in res["places"])

    everything = mod.browse_settings_dir(str(tmp_path), show_all=True)
    assert "notes.txt" in {f["name"] for f in everything["files"]}

    missing = mod.browse_settings_dir(str(tmp_path / "ghost"))
    assert missing["ok"] is True and missing["exists"] is False and missing["error"]


def test_browse_endpoint_serves_the_dialog_and_save_drops_into_it(studio_server, tmp_path):
    _, base = studio_server
    code, listed = _post(base + "/api/settings/browse", {"path": str(tmp_path)})
    assert code == 200 and listed["path"] == str(tmp_path)

    code, saved = _post(base + "/api/settings/save",
                        {"path": str(tmp_path), "name": "browse-me", "payload": {"scalp": {"enabled": True}}})
    assert code == 200
    code, again = _post(base + "/api/settings/browse", {"path": str(tmp_path)})
    assert [f["name"] for f in again["files"]] == ["browse-me.json"]

    # مسیر فایل هم پذیرفته می‌شود و به پوشهٔ خودش باز می‌شود (رفتار فایل‌گشتی)
    code, as_file = _post(base + "/api/settings/browse", {"path": str(tmp_path / "browse-me.json")})
    assert code == 200 and as_file["path"] == str(tmp_path)
