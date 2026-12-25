"""FROZEN_V2 Studio: clean UI (no champion/other motors) and read-only endpoints."""

from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from trade_mcp.v2_studio_app import FrozenV2Studio, make_handler

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = ("champion", "قهرمان", "brent", "bitcoin", "ethereum", "mt5", "v5", "گلد", "gold_demo")


def _real_slice(n: int = 240_000) -> list[tuple[float, float, float]]:
    from trade_mcp.candle_replay import parse_ticks

    path = ROOT / "history" / "2026-11" / "ticks.csv.gz"
    if not path.is_file():
        return []
    with gzip.open(path, "rt", encoding="utf-8-sig") as stream:
        lines = [next(stream) for _ in range(n)]
    ticks = parse_ticks("".join(lines), path.name)
    return [(t.ts, t.bid, t.ask) for t in ticks]


@pytest.fixture(scope="module")
def studio(tmp_path_factory: pytest.TempPathFactory) -> FrozenV2Studio:
    from trade_mcp.v2_prereg_engine import run_frozen_v2_engine

    rows = _real_slice()
    if not rows:
        pytest.skip("real Alpari tick slice not available")
    obj = object.__new__(FrozenV2Studio)
    obj.root = ROOT
    obj.tick_dirs = []
    obj.max_ticks = 10_000_000
    obj.symbol_filter = None
    obj.contract_value = 100.0
    obj.default_arm = "A"
    obj.files = []
    obj.rows = rows
    obj.tick_count = len(rows)
    obj.load_error = ""
    obj.arms = {}
    for arm in ("A", "B"):
        res = run_frozen_v2_engine(rows, arm=arm, lot=0.01)
        res["_points"] = FrozenV2Studio._pnl_points(arm, res)
        res["_pairs"] = FrozenV2Studio._pairs(res)
        obj.arms[arm] = res
    obj.candle_cache = {}
    obj.archive_sources = {"2026-11/ticks.csv.gz": [{"t": 1793574000, "o": 2400.0, "h": 2401.0,
                                                     "l": 2399.0, "c": 2400.0, "sp": 0.15}]}
    return obj


def test_studio_html_is_frozen_v2_only() -> None:
    html = (ROOT / "src" / "trade_mcp" / "web" / "studio.html").read_text(encoding="utf-8")
    low = html.lower()
    for word in FORBIDDEN:
        assert word not in low, f"forbidden legacy word in studio.html: {word}"
    for tab in ("tabBtnLive", "tabBtnPnl", "tabBtnOffline", "tabBtnReport", "tabBtnLogs"):
        assert f'id="{tab}"' in html
    assert "ORDERS=0" in html
    assert "FROZEN_V2" in html


def test_backend_source_has_no_champion_or_order_code() -> None:
    src = (ROOT / "src" / "trade_mcp" / "v2_studio_app.py").read_text(encoding="utf-8")
    low = src.lower()
    for word in FORBIDDEN:
        assert word not in low
    assert "OrderSend" not in src
    assert "MetaTrader5" not in src


def test_endpoints_serve_only_frozen_v2(studio: FrozenV2Studio) -> None:
    import threading
    from http.server import ThreadingHTTPServer

    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(studio))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        def get(path: str) -> dict:
            with urllib.request.urlopen(base + path, timeout=10) as resp:
                return json.load(resp)

        st = get("/api/state?arm=A")
        assert st["summary"]["orders"] == 0
        assert st["summary"]["config_hash"] == "a4b312c6780db745efeebbe434aa03ecf25c62a82bcf23fb43a74dbf888e4bfa"
        assert st["summary"]["net_usd"] == studio.arms["A"]["summary"]["net_usd"]
        assert st["open_positions"] == []
        assert [r["symbol"] for r in st["symbols_board"]] == ["FROZEN_V2/A", "FROZEN_V2/B"]

        assert isinstance(get("/api/candles?arm=A&tf=M5&limit=50")["pairs"], list)
        assert len(get("/api/ticks?arm=A&limit=100")["points"]) == 100
        assert get("/api/ticks?arm=A&limit=10")["points"][3]["price"] > 0
        assert len(get("/api/pnl_curve?arm=B")["points"]) == studio.arms["B"]["summary"]["n_legs"] + 1
        assert get("/api/motor")["orders"] == 0
        assert get("/api/offline_symbols")["symbols"] == ["2026-11/ticks.csv.gz"]
        assert "NOT_CONNECTED" in get("/api/clocks")["broker"]
        assert get("/api/report?arm=A")["text"].startswith("FROZEN_V2 STUDIO")
        assert get("/api/autostart")["enabled"] is False

        assert studio.arms["A"]["_pairs"], "fixture must contain at least one real FROZEN_V2 leg"
        pair = studio.arms["A"]["_pairs"][0]
        rep = get(f"/api/trade-report?arm=A&open_ts={pair['open_ts']}&close_ts={pair['close_ts']}")
        assert rep["ok"] is True and "FROZEN_V2" in rep["report"]

        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(urllib.request.Request(
                base + "/api/control", data=b"{}", headers={"Content-Type": "application/json"}))
        assert exc.value.code == 403
    finally:
        server.shutdown()
        thread.join(timeout=5)
