"""`trade-mcp ticks` must not drop ticks when the EA splits a range.

The EA caps how many rows it will put in one reply (InpMaxTickRows) so the
JSON file stays under the 8 MB read limit. If the exporter advanced to the end
of the requested chunk on a truncated reply, every tick after the cut would
vanish -- and the resulting "9 days" would quietly be less than 9 days.

The resume path is the whole point of the `last` field.
"""

from __future__ import annotations

import sys
from pathlib import Path

import trade_mcp.__main__ as m


class StubMT5:
    """Two-page EA: page 1 ends at 1796000300 and says truncated."""

    def __init__(self):
        self.calls = []

    def status(self):
        return {"ea_connected": True, "transport": "file", "ea_dir": "/x"}

    def ticks_history(self, symbol, f, t, limit=200000):
        self.calls.append((f, t))
        if f <= 1796000300:
            return {"truncated": True, "last": 1796000300,
                    "ticks": [{"time": f, "bid": 1.0, "ask": 1.1},
                              {"time": 1796000300, "bid": 2.0, "ask": 2.1}]}
        return {"truncated": False, "last": t,
                "ticks": [{"time": f, "bid": 3.0, "ask": 3.1}]}


class StubApp:
    def __init__(self, mt5):
        self.mt5 = mt5

    def close(self):
        pass


def test_truncated_reply_resumes_from_last_tick(tmp_path, monkeypatch):
    stub = StubMT5()
    monkeypatch.setattr(m, "build_app", lambda cfg: StubApp(stub), raising=False)
    monkeypatch.setattr("trade_mcp.app.build_app", lambda cfg: StubApp(stub))

    class Args:
        symbol = ["XAUUSD_i"]
        date_from = "1796000000"
        date_to = "1796003600"
        out = str(tmp_path)
        chunk = 3600
        limit = 200000

    rc = m.cmd_ticks(Args())
    assert rc == 0

    # second call must start right after the last tick of page 1, not at the
    # chunk boundary -- otherwise 1796000301..1796003599 is lost
    assert stub.calls[0] == (1796000000, 1796003600)
    assert stub.calls[1][0] == 1796000301

    out = list(Path(tmp_path).glob("*.jsonl"))
    assert len(out) == 1
    lines = out[0].read_text().strip().splitlines()
    assert len(lines) == 3, lines          # both page-1 ticks + the page-2 tick
    assert lines[-1].endswith('"ask": 3.1}')
