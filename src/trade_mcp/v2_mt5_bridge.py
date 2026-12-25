#!/usr/bin/env python3
"""Fresh, isolated file transport for the FROZEN_V2 MetaTrader 5 paper EA.

Talks only to ``FrozenV2EA.mq5`` inside ``<MQL5/Files>/<folder>`` (default
``frozen_v2``), never to any other EA, magic, account or state directory.
Every trading call is additionally guarded by an account login check and a
demo-account check on both the Python and the MQL5 side.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

EA_NAME = "FrozenV2EA"
ACCOUNT_TRADE_MODE_DEMO = 0
PARSE_GRACE = 0.75
ARMS: dict[str, dict[str, Any]] = {
    "A": {"login": 53362907, "magic": 20261207, "comment": "frozen_v2_A_ICDF"},
    "B": {"login": 53362912, "magic": 20261212, "comment": "frozen_v2_B_TP50"},
}


class BridgeError(RuntimeError):
    """Raised on transport, guard or broker errors."""


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _load_json_tolerant(path: Path) -> dict[str, Any] | None:
    """Read a JSON file that the EA may still be writing (parse grace)."""
    deadline = time.monotonic() + PARSE_GRACE
    while True:
        try:
            raw = path.read_text(encoding="utf-8").strip()
            if raw:
                obj = json.loads(raw)
                if isinstance(obj, dict):
                    return obj
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            pass
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.02)


class FrozenV2MT5Bridge:
    """One isolated bridge instance per FROZEN_V2 arm / demo account."""

    def __init__(self, files_dir: str | os.PathLike[str], *, arm: str,
                 expected_login: int | None = None, magic: int | None = None,
                 symbol: str = "XAUUSD_i", folder: str = "frozen_v2",
                 timeout: float = 10.0, poll: float = 0.02,
                 stale_after: float = 15.0) -> None:
        if arm not in ARMS:
            raise ValueError(f"arm must be A or B, got {arm!r}")
        self.arm = arm
        defaults = ARMS[arm]
        self.expected_login = int(expected_login or defaults["login"])
        self.magic = int(magic or defaults["magic"])
        self.symbol = symbol
        self.comment = defaults["comment"]
        self.folder = folder
        self.timeout = float(timeout)
        self.poll = float(poll)
        self.stale_after = float(stale_after)
        self.root = Path(files_dir).expanduser() / folder
        self.inbox = self.root / "in"
        self.outbox = self.root / "out"
        self.status_path = self.root / "status.json"

    def ensure_folders(self) -> None:
        self.inbox.mkdir(parents=True, exist_ok=True)
        self.outbox.mkdir(parents=True, exist_ok=True)

    def status(self, *, check_fresh: bool = True) -> dict[str, Any]:
        """Read the EA heartbeat and enforce identity / demo / magic guards."""
        try:
            st = self.status_path.stat()
        except OSError as exc:
            raise BridgeError(
                f"Arm {self.arm}: EA heartbeat not found at {self.status_path}. "
                f"Attach FrozenV2EA.mq5 to a chart in the MT5 terminal whose "
                f"MQL5/Files is {Path(self.root).parent}") from exc
        if check_fresh and (time.time() - st.st_mtime) > self.stale_after:
            raise BridgeError(f"Arm {self.arm}: FrozenV2EA heartbeat is stale "
                              f"({time.time() - st.st_mtime:.1f}s old)")
        data = _load_json_tolerant(self.status_path)
        if not data:
            raise BridgeError(f"Arm {self.arm}: cannot parse EA status.json")
        if data.get("ea") != EA_NAME:
            raise BridgeError(f"Arm {self.arm}: unexpected EA {data.get('ea')!r}, "
                              f"expected {EA_NAME}")
        if not data.get("alive", False):
            raise BridgeError(f"Arm {self.arm}: EA reports alive=false")
        if int(data.get("login", -1)) != self.expected_login:
            raise BridgeError(f"Arm {self.arm}: EA is on account "
                              f"{data.get('login')}, expected {self.expected_login}")
        if int(data.get("magic", -1)) != self.magic:
            raise BridgeError(f"Arm {self.arm}: EA magic {data.get('magic')} != {self.magic}")
        if data.get("symbol") != self.symbol:
            raise BridgeError(f"Arm {self.arm}: EA symbol {data.get('symbol')!r} != {self.symbol!r}")
        if not data.get("demo", False):
            raise BridgeError(f"Arm {self.arm}: REFUSING non-demo account "
                              f"{data.get('login')}")
        return data

    def call(self, cmd: str, **params: Any) -> dict[str, Any]:
        self.ensure_folders()
        self.status()
        req_id = f"{time.time_ns()}-{uuid.uuid4().hex[:8]}"
        req = {"id": req_id, "cmd": cmd, **params}
        req_path = self.inbox / f"{req_id}.json"
        resp_path = self.outbox / f"{req_id}.json"
        _atomic_write(req_path, json.dumps(req, separators=(",", ":")))
        deadline = time.monotonic() + self.timeout
        wrapped: dict[str, Any] | None = None
        last_err: str | None = None
        while time.monotonic() < deadline:
            if resp_path.exists():
                wrapped = _load_json_tolerant(resp_path)
                if wrapped is not None:
                    break
                last_err = "incomplete response JSON"
            time.sleep(self.poll)
        else:
            with contextlib.suppress(OSError):
                req_path.unlink(missing_ok=True)
            raise BridgeError(f"Arm {self.arm}: timeout on '{cmd}' "
                              f"({self.timeout}s){'; ' + last_err if last_err else ''}")
        with contextlib.suppress(OSError):
            resp_path.unlink(missing_ok=True)
        if wrapped is None or wrapped.get("id") != req_id:
            raise BridgeError(f"Arm {self.arm}: malformed response for '{cmd}'")
        resp = wrapped.get("response")
        if not isinstance(resp, dict):
            raise BridgeError(f"Arm {self.arm}: empty response for '{cmd}'")
        if resp.get("ok") is False:
            raise BridgeError(f"Arm {self.arm}: {cmd} failed: "
                              f"{resp.get('error', 'error')} — {resp.get('error_text', '')}")
        return resp

    def ping(self) -> dict[str, Any]:
        return self.call("ping")

    def account(self) -> dict[str, Any]:
        info = self.call("account")
        if int(info.get("login", -1)) != self.expected_login:
            raise BridgeError(f"Arm {self.arm}: account login mismatch {info.get('login')}")
        if bool(info.get("demo", False)) is not True or int(info.get("trade_mode", -1)) != ACCOUNT_TRADE_MODE_DEMO:
            raise BridgeError(f"Arm {self.arm}: REFUSING non-demo account "
                              f"{info.get('login')} (trade_mode={info.get('trade_mode')})")
        if float(info.get("balance", 0)) <= 0:
            raise BridgeError(f"Arm {self.arm}: empty/unknown account balance")
        return info

    def symbol_info(self) -> dict[str, Any]:
        info = self.call("symbol_info", symbol=self.symbol)
        if info.get("symbol") != self.symbol:
            raise BridgeError(f"Arm {self.arm}: symbol_info mismatch")
        return info

    def tick(self) -> dict[str, Any]:
        t = self.call("tick", symbol=self.symbol)
        if float(t.get("bid", 0)) <= 0 or float(t.get("ask", 0)) <= 0 or float(t.get("ask", 0)) < float(t.get("bid", 0)):
            raise BridgeError(f"Arm {self.arm}: invalid tick {t}")
        return t

    def positions(self) -> list[dict[str, Any]]:
        return list(self.call("positions").get("positions", []))

    def history_deals(self, from_epoch: int = 0) -> list[dict[str, Any]]:
        return list(self.call("history_deals", **{"from": int(from_epoch)}).get("deals", []))

    def open_leg(self, side: str, volume: float, *, dry_run: bool = True) -> dict[str, Any]:
        side = side.lower()
        if side not in ("buy", "sell"):
            raise ValueError("side must be 'buy' or 'sell'")
        if dry_run:
            return {"dry_run": True, "action": "OPEN", "side": side, "volume": volume,
                    "symbol": self.symbol, "magic": self.magic}
        if not self.status().get("allow_trading", False):
            raise BridgeError(f"Arm {self.arm}: FrozenV2EA InpAllowTrading=false "
                              "(enable it in the EA inputs to execute orders)")
        return self.call("trade_open", symbol=self.symbol, side=side,
                         volume=float(volume), magic=self.magic,
                         comment=self.comment, deviation=30)

    def close_position(self, ticket: int, *, dry_run: bool = True) -> dict[str, Any]:
        if dry_run:
            return {"dry_run": True, "action": "CLOSE", "ticket": int(ticket)}
        if not self.status().get("allow_trading", False):
            raise BridgeError(f"Arm {self.arm}: FrozenV2EA InpAllowTrading=false")
        return self.call("trade_close", ticket=int(ticket))

    def flatten(self, *, dry_run: bool = True) -> dict[str, Any]:
        if dry_run:
            return {"dry_run": True, "action": "FLATTEN"}
        if not self.status().get("allow_trading", False):
            raise BridgeError(f"Arm {self.arm}: FrozenV2EA InpAllowTrading=false")
        return self.call("flatten")

    def verify(self) -> dict[str, Any]:
        """One-shot preflight: EA status + demo account + symbol metadata."""
        return {"arm": self.arm, "expected_login": self.expected_login,
                "magic": self.magic, "status": self.ping(),
                "account": self.account(), "symbol": self.symbol_info()}
