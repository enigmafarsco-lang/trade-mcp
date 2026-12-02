"""Gold's account-equity entry breaker. Single writer: the locked Gold worker.

Day = UTC. The anchor is the first observed equity of that day, not a claim
about midnight while MT5 was offline. Never read an anchor from a UI report.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path


def _money(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value):
        raise ValueError("invalid guard equity")
    return float(value)


def _save(path: Path, state: dict) -> None:
    # Unlike disposable UI snapshots, do not fall back to a different location
    # or overwrite in place: the next process must read the same durable file.
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=path.stem + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
        if os.name == "posix":
            parent = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
    finally:
        Path(name).unlink(missing_ok=True)


class GoldDailyGuard:
    def __init__(self, state_path: Path | None, login: int, server: str, dry_run: bool):
        self.identity = {"login": login, "server": server, "dry_run": dry_run}
        key = hashlib.sha256(json.dumps(self.identity, sort_keys=True).encode()).hexdigest()[:24]
        self.path = (
            state_path.with_name(f"{state_path.stem}.daily-{key}.json") if state_path else None
        )
        self.legacy = state_path
        self.day = ""
        self.baseline = 0.0
        self.halted = False
        self.error = ""
        self.dirty = False

    def _restore(self, today: str, equity: float) -> None:
        if self.path is not None:
            try:
                record = json.loads(self.path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                pass
            else:
                if (
                    not isinstance(record, dict)
                    or record.get("identity") != self.identity
                    or not isinstance(record.get("halted"), bool)
                ):
                    raise ValueError("invalid daily checkpoint")
                day = date.fromisoformat(record["day"]).isoformat()
                self.baseline = _money(record["baseline"])
                self.day, self.halted = day, record["halted"]
                return
        # One-time upgrade: preserve a same-account, same-day v5.15 halt and
        # at least its previous session loss; never treat a prior day as today.
        baseline, halted = equity, False
        if self.legacy is not None:
            try:
                old = json.loads(self.legacy.read_text(encoding="utf-8"))
            except FileNotFoundError:
                old = {}
            if not isinstance(old, dict):
                raise ValueError("invalid legacy checkpoint")
            if (
                old.get("account_login") == self.identity["login"]
                and old.get("account_server") == self.identity["server"]
                and old.get("dry_run") is self.identity["dry_run"]
                and str(old.get("updated_utc", ""))[:10] == today
            ):
                if "daily_guard" in old:  # missing checkpoint is not a clean first install
                    raise ValueError("daily checkpoint missing")
                baseline = max(baseline, _money(old.get("start_balance_usd")))
                halted = old.get("daily_loss_halted") is True
        self.day, self.baseline, self.halted, self.dirty = today, baseline, halted, True

    def observe(self, equity: float, limit: float, *, now: datetime | None = None) -> None:
        today = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).date().isoformat()
        try:
            equity = _money(equity)
            if not self.day:
                self._restore(today, equity)
            if self.day > today:
                raise ValueError("UTC clock predates daily checkpoint")
            if self.day < today:
                self.day, self.baseline, self.halted, self.dirty = today, equity, False, True
            if not self.halted and limit > 0 and round(equity - self.baseline, 2) <= -limit:
                self.halted = self.dirty = True
            if self.dirty and self.path is not None:
                _save(
                    self.path,
                    {
                        "identity": self.identity,
                        "day": self.day,
                        "baseline": self.baseline,
                        "halted": self.halted,
                    },
                )
            self.dirty = False
            self.error = ""
        except (OSError, ValueError, TypeError, KeyError) as exc:
            # Retry on the next verified account read. Never enable entries or
            # discard an in-memory trip just because persistence failed.
            self.error = f"daily checkpoint unavailable ({type(exc).__name__})"

    def report(self, equity: float) -> dict:
        return {
            "day_utc": self.day or None,
            "baseline_equity": self.baseline if self.day else None,
            "equity_change": round(equity - self.baseline, 2) if self.day else None,
            "halted": self.halted,
            "error": self.error or None,
        }
