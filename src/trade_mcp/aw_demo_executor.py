"""MT5 Demo-Only Live Execution Adapter for COMBO_AW_V5_24H.

Translates `AllWeatherPaperSuite(engine_version="v5")` events (`OPEN_L1`, `FIRE_ADD`,
`PARTIAL_TP`, `CLOSE_ALL`) + live trailing stop updates into real MetaTrader 5 orders
via `NativeBridge` — strictly restricted to VERIFIED DEMO accounts.

Hard Safety Invariants:
  1. Refuses to start or submit ANY order unless `account_info()["trade_mode"] == "demo"`.
  2. Defaults to `dry_run=True` (`ORDERS=0`); real Demo submission requires explicit opt-in.
  3. Every order carries a unique `"aw5:..."` comment tag and broker-side protective SL;
     the executor NEVER modifies or closes manual trades or positions without `"aw5:"`.
  4. Handles MT5 Native MCP's whole-ticket close limitation cleanly: splits VSNAP6's
     50%-partial Leg-1 entry into two equal half-tickets (`tp50` + `runner`) on Hedging
     accounts, with automatic opposite-order fallback on Netting accounts.
  5. Enforces per-order lot cap, total open lot cap, broker stops_level sanitization,
     daily Demo loss circuit breaker, and periodic broker-SL reconciliation.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .all_weather_paper import AllWeatherPaperSuite
from .gold_daily_guard import GoldDailyGuard

REQUIRED_NATIVE_TOOLS: tuple[str, ...] = (
    "get_trading_account_info",
    "get_trading_open_positions",
    "trade_send_market_order",
    "trade_modify_sl_tp",
    "trade_close_single_position",
)

ENGINE_SHORT_TAGS: dict[str, str] = {
    "SHOCK10_DYN_RUN": "SHK",
    "VSNAP6_24H": "VS6",
    "VSNAP6_24H_VARLOT": "VSV",
    "VSNAP_SHOCK_6": "VS6",
    "MACRO_WAVE_DYN": "MAC",
    "ZSCORE_MR_24H": "ZMR",
}


class DemoSafetyError(RuntimeError):
    """Raised whenever a hard Demo-only safety gate fails (e.g. non-demo account)."""


@dataclass
class DemoExecutionConfig:
    symbol: str = "XAUUSD_i"
    dry_run: bool = True
    max_order_lot: float = 0.40
    max_total_lot: float = 1.20
    max_daily_loss_usd: float = 150.0
    min_stop_distance: float = 0.30
    sl_modify_step: float = 0.25
    sl_modify_min_interval_sec: float = 2.0
    reconcile_interval_sec: float = 5.0
    comment_prefix: str = "aw5"
    state_path: Path | None = None
    orders_log_path: Path | None = None


@dataclass
class TrackedTicket:
    ticket: int
    engine: str
    wave_id: int
    role: str  # "tp50" | "runner" | "leg"
    side: str  # "buy" | "sell"
    volume: float
    open_price: float
    last_sl: float
    comment: str
    opened_ts: float
    last_sl_sync_ts: float = 0.0


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _write_atomic_json(path: Path, payload: dict[str, Any]) -> None:
    """Write JSON resiliently across Linux/ext4 as well as dirty NTFS/exFAT mounts."""
    from trade_mcp.studio_app import write_resilient_json

    root_guess = path.parents[2] if len(path.parents) >= 3 and path.parent.name == "paper_live" else None
    write_resilient_json(path, payload, root=root_guess)


def _append_private_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)


def assert_demo_account(account: dict[str, Any]) -> None:
    """Hard non-negotiable Demo-only gate. Raises DemoSafetyError for real/contest/unknown accounts."""
    mode = str(account.get("trade_mode") or "").strip().lower()
    if mode != "demo":
        raise DemoSafetyError(
            f"SAFETY BLOCK: Connected MT5 account is trade_mode={mode!r}, NOT 'demo'. "
            "Refusing to run real orders on a non-demo account."
        )
    login = account.get("login")
    server = str(account.get("server") or "").strip()
    if not login or not server:
        raise DemoSafetyError("SAFETY BLOCK: MT5 account login/server could not be verified.")


def _usd_balances(account: dict[str, Any]) -> tuple[float, float]:
    if account.get("currency") != "USD" or account.get("account_money_verified") is False:
        raise DemoSafetyError("USD balance and equity were not verified")
    try:
        values = [account[k] for k in ("balance", "equity")]
        if any(isinstance(v, bool) or not math.isfinite(float(v)) for v in values):
            raise ValueError
        return float(values[0]), float(values[1])
    except (KeyError, TypeError, ValueError) as exc:
        raise DemoSafetyError("USD balance and equity were not verified") from exc


def _call_open(bridge: Any, **kwargs: Any) -> dict[str, Any]:
    if hasattr(bridge, "open_order"):
        return bridge.open_order(**kwargs)
    return bridge.trade_open(**kwargs)


def _call_modify(bridge: Any, **kwargs: Any) -> dict[str, Any]:
    if hasattr(bridge, "modify_position"):
        return bridge.modify_position(**kwargs)
    return bridge.trade_modify(**kwargs)


def _call_close(bridge: Any, **kwargs: Any) -> dict[str, Any]:
    if hasattr(bridge, "close_position"):
        return bridge.close_position(**kwargs)
    return bridge.trade_close(**kwargs)


def verify_demo_preflight(bridge: Any, symbol: str) -> dict[str, Any]:
    """Run a strictly read-only preflight verifying MT5 Demo account, symbol specs, and order tools."""
    if symbol != "XAUUSD_i":
        raise DemoSafetyError("Gold Demo executor is restricted to XAUUSD_i")
    account = bridge.account_info(fresh=True)
    assert_demo_account(account)
    balance, equity = _usd_balances(account)

    sym_info = bridge.symbol_info(symbol)
    if not sym_info or sym_info.get("symbol") != symbol:
        raise DemoSafetyError("SAFETY BLOCK: broker did not return the exact Gold symbol")
    positions = bridge.positions()

    available_tools: set[str] = set()
    inner = getattr(bridge, "bridge", bridge)
    if hasattr(inner, "available_tools"):
        try:
            available_tools = set(inner.available_tools())
        except Exception:
            available_tools = set()
    elif hasattr(inner, "_connect"):
        try:
            tools = inner._connect().list_tools()
            available_tools = {str(t.get("name") or "") for t in tools if isinstance(t, dict)}
        except Exception:
            available_tools = set()

    missing_tools = [t for t in REQUIRED_NATIVE_TOOLS if available_tools and t not in available_tools]
    warnings: list[str] = []
    if account.get("trade_allowed") is False:
        warnings.append("MT5 account trade_allowed=False (check Algo Trading button / account permissions in MT5).")
    if account.get("trade_expert") is False:
        warnings.append("MT5 trade_expert=False (enable Algo Trading in MT5 toolbar before Monday open).")
    if missing_tools:
        warnings.append(f"Missing MT5 MCP trading tools: {', '.join(missing_tools)}")

    owned_open = [
        p for p in positions if str(p.get("comment") or "").startswith("aw5:")
    ]
    manual_open = [
        p for p in positions if not str(p.get("comment") or "").startswith("aw5:")
    ]
    if owned_open:
        warnings.append(f"Found {len(owned_open)} existing aw5:* Demo position(s) already open.")
    if manual_open:
        warnings.append(
            f"Found {len(manual_open)} other open position(s) on Demo (bot will NOT touch them)."
        )

    ok = (
        str(account.get("trade_mode") or "").lower() == "demo"
        and bool(sym_info)
        and not missing_tools
    )
    return {
        "ok": ok,
        "demo_verified": True,
        "trade_allowed": bool(account.get("trade_allowed", True)),
        "trade_expert": bool(account.get("trade_expert", True)),
        "account": {
            "login": account.get("login"),
            "server": account.get("server"),
            "company": account.get("company"),
            "currency": account.get("currency"),
            "trade_mode": account.get("trade_mode"),
            "balance": round(balance, 2),
            "equity": round(equity, 2),
            "margin_free": round(float(account.get("margin_free") or 0.0), 2),
            "leverage": account.get("leverage"),
        },
        "symbol_info": {
            "symbol": sym_info.get("symbol") or symbol,
            "digits": int(sym_info.get("digits") or 2),
            "point": float(sym_info.get("point") or 0.01),
            "volume_min": float(sym_info.get("volume_min") or 0.01),
            "volume_step": float(sym_info.get("volume_step") or 0.01),
            "volume_max": float(sym_info.get("volume_max") or 100.0),
            "stops_level": int(sym_info.get("stops_level") or 0),
            "contract_size": float(sym_info.get("trade_contract_size") or 100.0),
            "bid": float(sym_info.get("bid") or 0.0),
            "ask": float(sym_info.get("ask") or 0.0),
        },
        "missing_tools": missing_tools,
        "owned_open_count": len(owned_open),
        "manual_open_count": len(manual_open),
        "warnings": warnings,
    }


@dataclass
class AllWeatherDemoExecutor:
    """Executes COMBO_AW_V5_24H signals cleanly on a verified MT5 Demo account."""

    bridge: Any
    cfg: DemoExecutionConfig
    digits: int = 2
    point: float = 0.01
    volume_min: float = 0.01
    volume_step: float = 0.01
    volume_max: float = 100.0
    stops_level_points: int = 0

    engine_tickets: dict[str, list[TrackedTicket]] = field(default_factory=dict)
    orders_sent: int = 0
    orders_filled: int = 0
    orders_rejected: int = 0
    sl_modifies: int = 0
    closes_sent: int = 0
    broker_sl_reconciles: int = 0
    _daily: GoldDailyGuard | None = field(default=None, init=False, repr=False)
    trade_permitted: bool = True
    last_entry_event: dict[str, Any] = field(default_factory=dict)

    start_balance_usd: float = 0.0
    broker_balance_usd: float = 0.0
    broker_equity_usd: float = 0.0
    broker_floating_usd: float = 0.0
    account_login: int = 0
    account_server: str = ""

    _run_tag: str = field(default_factory=lambda: uuid.uuid4().hex[:10], init=False, repr=False)
    _seq: int = field(default=0, init=False, repr=False)
    _last_reconcile_mono: float = field(default=0.0, init=False, repr=False)
    _dry_ticket_counter: int = field(default=900000, init=False, repr=False)

    @property
    def daily_loss_halted(self) -> bool:
        return self._daily is None or self._daily.halted or bool(self._daily.error)

    def daily_guard_report(self) -> dict[str, Any]:
        return self._daily.report(self.broker_equity_usd) if self._daily else {"error": "not initialized"}

    def _observe_account(self, acct: dict[str, Any]) -> None:
        # Zero equity is a real loss, not a missing value. Do not reuse a stale
        # mark before sending an open/add, or roll the day on a chart timestamp.
        assert self._daily is not None
        try:
            balance, equity = _usd_balances(acct)
        except DemoSafetyError as exc:
            self._daily.error = str(exc)  # no new entries; keep protective/exit paths available
            return
        self.broker_balance_usd, self.broker_equity_usd = balance, equity
        self.broker_floating_usd = round(equity - balance, 2)
        self.trade_permitted = acct.get("trade_allowed") is not False and acct.get("trade_expert") is not False
        was_halted = self._daily.halted
        self._daily.observe(equity, self.cfg.max_daily_loss_usd)
        if self._daily.halted and not was_halted:
            self._log_action("DAILY_LOSS_HALT", self.daily_guard_report())
            self._persist_state()

    def initialize(self) -> dict[str, Any]:
        """Verify Demo account + symbol specs and record starting Demo balance."""
        if not math.isfinite(self.cfg.max_daily_loss_usd) or self.cfg.max_daily_loss_usd <= 0:
            raise DemoSafetyError("Daily USD loss limit must be positive and finite")
        info = verify_demo_preflight(self.bridge, self.cfg.symbol)
        if not info["ok"]:
            raise DemoSafetyError("SAFETY BLOCK: Gold Demo preflight did not pass")
        acct = info["account"]
        sinfo = info["symbol_info"]
        self.digits = int(sinfo["digits"])
        self.point = float(sinfo["point"])
        self.volume_min = max(0.01, float(sinfo["volume_min"]))
        self.volume_step = max(0.01, float(sinfo["volume_step"]))
        self.volume_max = max(self.volume_min, float(sinfo["volume_max"]))
        self.stops_level_points = max(0, int(sinfo["stops_level"]))
        self.account_login = int(acct["login"] or 0)
        self.account_server = str(acct["server"] or "")
        self.start_balance_usd = float(acct["balance"])
        self._daily = GoldDailyGuard(self.cfg.state_path, self.account_login, self.account_server, self.cfg.dry_run)
        self._observe_account({**acct, "trade_allowed": info["trade_allowed"], "trade_expert": info["trade_expert"]})
        self._persist_state()
        return info

    def verified_session_account(self) -> dict[str, Any]:
        """Refuse all broker writes after a real/unknown account or login/server switch."""
        acct = self.bridge.account_info(fresh=True)
        assert_demo_account(acct)
        if (self.cfg.symbol != "XAUUSD_i" or str(acct["login"]) != str(self.account_login)
                or acct["server"] != self.account_server):
            raise DemoSafetyError("SAFETY BLOCK: Gold Demo symbol or account changed since preflight")
        return acct

    @property
    def session_pnl_usd(self) -> float:
        if self._daily is None:
            return 0.0
        return round(self.broker_equity_usd - self.start_balance_usd, 2)

    def total_tracked_volume(self) -> float:
        return round(
            sum(t.volume for lst in self.engine_tickets.values() for t in lst),
            4,
        )

    def all_tracked_tickets(self) -> list[TrackedTicket]:
        return [t for lst in self.engine_tickets.values() for t in lst]

    def _next_comment(self, eng_name: str, wave_id: int, role: str) -> str:
        self._seq += 1
        tag = ENGINE_SHORT_TAGS.get(eng_name, eng_name[:3].upper())
        # A ticket from a previous run can still be open. Put the unique
        # portion first so the MT5 31-character limit cannot truncate it.
        raw = f"{self.cfg.comment_prefix}:{self._run_tag}:{self._seq:x}:{tag}:w{int(wave_id)}:{role}"
        return raw[:31]

    def _quantize_volume(self, raw_vol: float) -> float:
        v = min(float(raw_vol), float(self.cfg.max_order_lot), float(self.volume_max))
        if v + 1e-9 < self.volume_min:
            return 0.0
        steps = math.floor((v + 1e-9) / self.volume_step)
        q = round(steps * self.volume_step, 4)
        return q if q + 1e-9 >= self.volume_min else 0.0

    def _min_stop_dist(self) -> float:
        broker_dist = float(self.stops_level_points) * float(self.point)
        return max(float(self.cfg.min_stop_distance), broker_dist + 2.0 * float(self.point))

    def _sanitize_sl(self, side: str, raw_sl: float, *, bid: float, ask: float) -> float | None:
        if raw_sl <= 0.0 or not math.isfinite(raw_sl):
            return None
        sl = round(float(raw_sl), self.digits)
        min_d = self._min_stop_dist()
        if side == "buy":
            if sl >= bid - min_d:
                return None
        elif sl <= ask + min_d:
            return None
        return sl

    def _log_action(self, action: str, payload: dict[str, Any]) -> None:
        if (action.startswith(("OPEN_", "BLOCK_", "SKIP_")) or action in ("DEMO_OPEN_OK", "DRY_OPEN")):
            self.last_entry_event = {"action": action, "utc": _iso_now()}
        if self.cfg.orders_log_path is None:
            return
        row = {
            "ts_utc": _iso_now(),
            "action": action,
            "dry_run": self.cfg.dry_run,
            "symbol": self.cfg.symbol,
            **payload,
        }
        with contextlib.suppress(OSError):
            _append_private_jsonl(self.cfg.orders_log_path, row)

    def _persist_state(self) -> None:
        if self.cfg.state_path is None or (self._daily and self._daily.error):
            return
        payload = {
            "updated_utc": _iso_now(),
            "symbol": self.cfg.symbol,
            "dry_run": self.cfg.dry_run,
            "account_login": self.account_login,
            "account_server": self.account_server,
            "start_balance_usd": self.start_balance_usd,
            "broker_balance_usd": self.broker_balance_usd,
            "broker_equity_usd": self.broker_equity_usd,
            "daily_loss_halted": self.daily_loss_halted,
            "daily_guard": self.daily_guard_report(),
            "orders_sent": self.orders_sent,
            "orders_filled": self.orders_filled,
            "orders_rejected": self.orders_rejected,
            "tracked": {
                eng: [asdict(t) for t in lst]
                for eng, lst in self.engine_tickets.items()
                if lst
            },
        }
        with contextlib.suppress(OSError):
            _write_atomic_json(self.cfg.state_path, payload)

    def _resolve_live_ticket(self, *, comment: str, side: str, eng_name: str, wave_id: int,
                             volume: float, hedging: bool) -> int:
        """Require position evidence, not a deal/order number or same-side guess."""
        for pos in self.bridge.positions():
            if pos.get("symbol") != self.cfg.symbol or pos.get("type") != side:
                continue
            tid = int(pos.get("ticket") or 0)
            if tid > 0 and pos.get("comment") == comment:
                return tid
            # Netting brokers may preserve the first leg's comment. Verify
            # the same tracked wave and the expected increase in its volume.
            if not hedging and any(tt.wave_id == wave_id and self._matches_position(tt, pos)
                                   and abs(float(pos.get("volume") or 0) - tt.volume - volume) < 1e-6
                                   for tt in self.engine_tickets.get(eng_name, [])):
                return tid
        raise DemoSafetyError("Gold fill reported but position identity unverified; inspect MT5")

    def _matches_position(self, tt: TrackedTicket, pos: dict[str, Any]) -> bool:
        return (str(pos.get("ticket")) == str(tt.ticket) and pos.get("symbol") == self.cfg.symbol
                and pos.get("type") == tt.side and tt.comment.startswith("aw5:")
                and pos.get("comment") == tt.comment)

    def _owned_position(self, tt: TrackedTicket) -> dict[str, Any] | None:
        pos = next((p for p in self.bridge.positions() if str(p.get("ticket")) == str(tt.ticket)), None)
        if pos is not None and (not self._matches_position(tt, pos) or float(pos.get("volume") or 0) > tt.volume + 1e-6):
            raise DemoSafetyError(f"SAFETY BLOCK: cannot verify ownership of Gold ticket {tt.ticket}")
        return pos

    def _send_open_order(
        self,
        *,
        eng_name: str,
        wave_id: int,
        role: str,
        side: str,
        volume: float,
        sl: float,
        bid: float,
        ask: float,
        ts: float,
    ) -> TrackedTicket | None:
        q_vol = self._quantize_volume(volume)
        if q_vol <= 0.0:
            self._log_action("SKIP_BAD_VOLUME", {"engine": eng_name, "requested": volume})
            return None
        if self.total_tracked_volume() + q_vol > self.cfg.max_total_lot + 1e-9:
            self._log_action(
                "BLOCK_MAX_TOTAL_LOT",
                {"engine": eng_name, "requested": q_vol, "open_total": self.total_tracked_volume()},
            )
            return None

        comment = self._next_comment(eng_name, wave_id, role)
        ref_px = ask if side == "buy" else bid

        acct = self.verified_session_account()
        self._observe_account(acct)
        if self.daily_loss_halted or (not self.cfg.dry_run and not self.trade_permitted):
            self._log_action("BLOCK_ENTRY", {"engine": eng_name, "daily_guard": self.daily_guard_report(),
                                             "trade_permitted": self.trade_permitted})
            return None

        if self.cfg.dry_run:
            self._dry_ticket_counter += 1
            self.orders_sent += 1
            self.orders_filled += 1
            tt = TrackedTicket(
                ticket=self._dry_ticket_counter,
                engine=eng_name,
                wave_id=wave_id,
                role=role,
                side=side,
                volume=q_vol,
                open_price=ref_px,
                last_sl=sl,
                comment=comment,
                opened_ts=ts,
                last_sl_sync_ts=ts,
            )
            self._log_action("DRY_OPEN", asdict(tt))
            return tt

        # On netting (or unknown margin mode), an order could change an
        # unrelated Gold position, even with a unique order comment.
        mode = str(acct.get("margin_mode")).lower().removeprefix("account_margin_mode_")
        hedging = mode in ("2", "retail_hedging", "hedging")
        if not hedging:
            ours = self.engine_tickets.get(eng_name, [])
            for pos in self.bridge.positions():
                if pos.get("symbol") == self.cfg.symbol and not any(
                    tt.side == side and tt.wave_id == wave_id and self._matches_position(tt, pos) for tt in ours
                ):
                    self._log_action("BLOCK_UNRELATED_POSITION", {"engine": eng_name})
                    return None

        self.orders_sent += 1
        try:
            res = _call_open(
                self.bridge,
                symbol=self.cfg.symbol,
                side=side,
                volume=q_vol,
                sl=sl,
                tp=0.0,
                comment=comment,
            )
        except Exception as exc:
            self.orders_rejected += 1
            self._log_action(
                "OPEN_ERROR",
                {"engine": eng_name, "side": side, "volume": q_vol, "sl": sl, "error": str(exc)},
            )
            return None

        retcode = int(res.get("reported_retcode", res.get("retcode")) or 0)
        if retcode in (0, 10008, 10010):
            self._log_action("OPEN_UNCONFIRMED", {"engine": eng_name, "comment": comment, "result": res})
            raise DemoSafetyError(f"Gold order not fully filled (retcode={retcode}); inspect MT5")
        if retcode != 10009:
            self.orders_rejected += 1
            self._log_action(
                "OPEN_REJECTED",
                {"engine": eng_name, "side": side, "volume": q_vol, "sl": sl, "result": res},
            )
            return None

        try:
            live_ticket = self._resolve_live_ticket(comment=comment, side=side, eng_name=eng_name,
                                                    wave_id=wave_id, volume=q_vol, hedging=hedging)
        except Exception as exc:
            self._log_action("OPEN_UNCONFIRMED", {"engine": eng_name, "comment": comment, "result": res})
            raise DemoSafetyError("Gold fill reported but position identity unverified; inspect MT5") from exc
        fill_px = float(res.get("price") or ref_px)
        self.orders_filled += 1
        tt = TrackedTicket(
            ticket=live_ticket,
            engine=eng_name,
            wave_id=wave_id,
            role=role,
            side=side,
            volume=q_vol,
            open_price=round(fill_px, self.digits),
            last_sl=sl,
            comment=comment,
            opened_ts=ts,
            last_sl_sync_ts=ts,
        )
        self._log_action("DEMO_OPEN_OK", {**asdict(tt), "retcode": retcode})
        return tt

    def _modify_ticket_sl(self, tt: TrackedTicket, new_sl: float, *, bid: float, ask: float, ts: float, force: bool = False) -> bool:
        san = self._sanitize_sl(tt.side, new_sl, bid=bid, ask=ask)
        if san is None:
            return False
        if not force:
            if (ts - tt.last_sl_sync_ts) < self.cfg.sl_modify_min_interval_sec:
                return False
            # Only tighten SL (or fix unset SL) by at least sl_modify_step
            if tt.last_sl > 0.0:
                delta = (san - tt.last_sl) if tt.side == "buy" else (tt.last_sl - san)
                if delta < self.cfg.sl_modify_step - 1e-9:
                    return False
        if abs(san - tt.last_sl) < self.point:
            return False

        if self.cfg.dry_run:
            tt.last_sl = san
            tt.last_sl_sync_ts = ts
            self.sl_modifies += 1
            self._log_action("DRY_SL_MODIFY", {"ticket": tt.ticket, "engine": tt.engine, "sl": san})
            return True

        self.verified_session_account()
        if self._owned_position(tt) is None:
            return False
        try:
            res = _call_modify(self.bridge, ticket=tt.ticket, sl=san, tp=0.0)
            retcode = int(res.get("retcode") or 0)
            if retcode in (10009, 10008, 10025):  # DONE / PLACED / NO_CHANGES
                tt.last_sl = san
                tt.last_sl_sync_ts = ts
                self.sl_modifies += 1
                self._log_action("DEMO_SL_MODIFY_OK", {"ticket": tt.ticket, "engine": tt.engine, "sl": san})
                return True
            self._log_action("SL_MODIFY_REJECTED", {"ticket": tt.ticket, "sl": san, "result": res})
        except Exception as exc:
            self._log_action("SL_MODIFY_ERROR", {"ticket": tt.ticket, "sl": san, "error": str(exc)})
        return False

    def _close_ticket(self, tt: TrackedTicket, *, reason: str) -> bool:
        if self.cfg.dry_run:
            self.closes_sent += 1
            self._log_action("DRY_CLOSE", {"ticket": tt.ticket, "engine": tt.engine, "reason": reason})
            return True
        self.verified_session_account()
        if self._owned_position(tt) is None:
            self._log_action("DEMO_ALREADY_CLOSED", {"ticket": tt.ticket, "reason": reason})
            return True
        try:
            res = _call_close(self.bridge, ticket=tt.ticket)
            self.closes_sent += 1
            code = int(res.get("reported_retcode", res.get("retcode")) or 0)
            if code == 10036:  # TRADE_RETCODE_POSITION_CLOSED
                self._log_action("DEMO_ALREADY_CLOSED", {"ticket": tt.ticket, "reason": reason})
                return True
            if code != 10009:  # a non-throwing reply is not necessarily a fill
                self._log_action("CLOSE_ERROR", {"ticket": tt.ticket, "reason": reason, "result": res})
                return False
            self._log_action("DEMO_CLOSE_OK", {"ticket": tt.ticket, "engine": tt.engine, "reason": reason, "result": res})
            return True
        except Exception as exc:
            self._log_action("CLOSE_ERROR", {"ticket": tt.ticket, "engine": tt.engine, "reason": reason, "error": str(exc)})
            return False

    def handle_events(
        self,
        events: list[dict[str, Any]],
        *,
        suite: AllWeatherPaperSuite,
        bid: float,
        ask: float,
        ts: float,
    ) -> list[str]:
        """Mirror strategy events onto the verified MT5 Demo account; returns human-readable action notes."""
        notes: list[str] = []
        for ev in events:
            etype = str(ev.get("type") or "")
            eng_name = str(ev.get("engine") or "")
            if not eng_name:
                continue

            if etype == "OPEN_L1":
                if self.daily_loss_halted:
                    suite.close_engine(eng_name, ts=ts, bid=bid, ask=ask, reason="daily_loss_halt")
                    notes.append(f"[HALT] Blocked {eng_name} open: {self.daily_guard_report()}")
                    continue

                side = str(ev.get("side") or "").lower()
                leg_lot = float(ev.get("leg_lot") or 0.01)
                raw_sl = float(ev.get("stop") or 0.0)
                wave_id = int(ev.get("wave_id") or 0)
                sl = self._sanitize_sl(side, raw_sl, bid=bid, ask=ask)
                if sl is None:
                    suite.close_engine(eng_name, ts=ts, bid=bid, ask=ask, reason="sl_too_close_to_market")
                    notes.append(f"[SKIP] {eng_name} SL {raw_sl:.2f} too close to market ({bid:.2f}/{ask:.2f})")
                    continue

                # Split VSNAP6 Leg-1 into two equal half-tickets (tp50 + runner) so 50% partial bank
                # works natively with MT5 MCP's whole-ticket trade_close_single_position!
                eng_obj = suite.engines.get(eng_name)
                wants_partial = bool(
                    eng_obj is not None
                    and getattr(getattr(eng_obj, "cfg", None), "partial_arm_price", 0.0) > 0.0
                    and leg_lot + 1e-9 >= (2.0 * self.volume_min)
                )
                opened = self.engine_tickets.setdefault(eng_name, [])
                if opened:
                    raise DemoSafetyError(f"SAFETY BLOCK: {eng_name} still has tracked exposure")
                if wants_partial:
                    half = self._quantize_volume(leg_lot * 0.5)
                    if half > 0.0:
                        t1 = self._send_open_order(
                            eng_name=eng_name, wave_id=wave_id, role="tp50", side=side,
                            volume=half, sl=sl, bid=bid, ask=ask, ts=ts,
                        )
                        if t1 is not None:
                            opened.append(t1)
                            self._persist_state()  # first leg is owned even if second verification fails
                            t2 = self._send_open_order(
                                eng_name=eng_name, wave_id=wave_id, role="runner", side=side,
                                volume=half, sl=sl, bid=bid, ask=ask, ts=ts,
                            )
                            if t2 is not None:
                                if t2.ticket == t1.ticket:
                                    # Netting account merged both halves into one ticket
                                    t1.volume = round(t1.volume + t2.volume, 4)
                                else:
                                    opened.append(t2)
                else:
                    t1 = self._send_open_order(
                        eng_name=eng_name, wave_id=wave_id, role="leg", side=side,
                        volume=leg_lot, sl=sl, bid=bid, ask=ask, ts=ts,
                    )
                    if t1 is not None:
                        opened.append(t1)

                if opened:
                    t_ids = ",".join(str(x.ticket) for x in opened)
                    tot_v = sum(x.volume for x in opened)
                    mode_lbl = "DRY" if self.cfg.dry_run else "MT5 DEMO"
                    notes.append(
                        f"[{mode_lbl}] OPEN {side.upper()} {tot_v:.2f} lot @ {opened[0].open_price:.2f} "
                        f"| SL={sl:.2f} | ticket={t_ids}"
                    )
                else:
                    # Keep strategy in sync when broker rejects or blocks open
                    suite.close_engine(eng_name, ts=ts, bid=bid, ask=ask, reason="broker_open_rejected")
                    notes.append(f"[REJECTED] {eng_name} open failed — synced flat")
                self._persist_state()

            elif etype == "FIRE_ADD":
                existing = self.engine_tickets.get(eng_name, [])
                if not existing or self.daily_loss_halted:
                    continue
                side = str(ev.get("side") or existing[0].side).lower()
                add_lot = float(ev.get("leg_lot") or 0.01)
                raw_sl = float(ev.get("stop") or 0.0)
                wave_id = int(ev.get("wave_id") or existing[0].wave_id)
                sl = self._sanitize_sl(side, raw_sl, bid=bid, ask=ask) or existing[0].last_sl
                t_add = self._send_open_order(
                    eng_name=eng_name, wave_id=wave_id, role="leg", side=side,
                    volume=add_lot, sl=sl, bid=bid, ask=ask, ts=ts,
                )
                if t_add is not None:
                    if any(x.ticket == t_add.ticket for x in existing):
                        # Netting merge
                        for x in existing:
                            if x.ticket == t_add.ticket:
                                x.volume = round(x.volume + t_add.volume, 4)
                                break
                    else:
                        existing.append(t_add)
                    # Tighten SL across all legs of this wave to the new locked stop
                    for x in existing:
                        self._modify_ticket_sl(x, sl, bid=bid, ask=ask, ts=ts, force=True)
                    mode_lbl = "DRY" if self.cfg.dry_run else "MT5 DEMO"
                    notes.append(
                        f"[{mode_lbl}] ADD {side.upper()} +{t_add.volume:.2f} lot @ {t_add.open_price:.2f} "
                        f"| SL={sl:.2f} | ticket={t_add.ticket}"
                    )
                self._persist_state()

            elif etype == "PARTIAL_TP":
                existing = self.engine_tickets.get(eng_name, [])
                if not existing:
                    continue
                new_sl = float(ev.get("stop") or 0.0)
                closed_vol = float(ev.get("closed_volume") or 0.0)
                tp_leg = next((x for x in existing if x.role == "tp50"), None)
                if tp_leg is not None and len(existing) >= 2:
                    # Hedging account: close the dedicated tp50 half-ticket cleanly
                    if not self._close_ticket(tp_leg, reason="partial_tp_50pct"):
                        continue
                    existing.remove(tp_leg)
                    for rem in existing:
                        self._modify_ticket_sl(rem, new_sl, bid=bid, ask=ask, ts=ts, force=True)
                    mode_lbl = "DRY" if self.cfg.dry_run else "MT5 DEMO"
                    notes.append(
                        f"[{mode_lbl}] P50% CLOSED ticket={tp_leg.ticket} ({tp_leg.volume:.2f} lot) "
                        f"| Runner SL->{new_sl:.2f}"
                    )
                elif len(existing) == 1 and closed_vol > 0.0:
                    # Netting fallback: send opposite market order for 50% volume to scale out
                    sole = existing[0]
                    opp_side = "sell" if sole.side == "buy" else "buy"
                    q_close = self._quantize_volume(min(closed_vol, sole.volume - self.volume_min))
                    if q_close > 0.0:
                        if not self.cfg.dry_run:
                            acct = self.verified_session_account()
                            mode = str(acct.get("margin_mode")).lower().removeprefix("account_margin_mode_")
                            pos = self._owned_position(sole)
                            if (mode not in ("0", "retail_netting", "netting", "1", "exchange")
                                    or not pos or not 0 < q_close < float(pos.get("volume") or 0)):
                                self._log_action("BLOCK_UNVERIFIED_NETTING_REDUCTION", {"ticket": sole.ticket})
                                continue
                            try:
                                partial = _call_open(
                                    self.bridge,
                                    symbol=self.cfg.symbol,
                                    side=opp_side,
                                    volume=q_close,
                                    sl=0.0,
                                    tp=0.0,
                                    comment=self._next_comment(eng_name, sole.wave_id, "p50"),
                                )
                                self.closes_sent += 1
                                if int(partial.get("reported_retcode", partial.get("retcode")) or 0) != 10009:
                                    raise ValueError(f"partial close not confirmed: {partial.get('retcode')}")
                            except Exception as exc:
                                self._log_action("NETTING_P50_ERROR", {"ticket": sole.ticket, "error": str(exc)})
                                continue
                        sole.volume = round(max(self.volume_min, sole.volume - q_close), 4)
                        self._modify_ticket_sl(sole, new_sl, bid=bid, ask=ask, ts=ts, force=True)
                        mode_lbl = "DRY" if self.cfg.dry_run else "MT5 DEMO"
                        notes.append(f"[{mode_lbl}] P50% NETTING -{q_close:.2f} lot | Runner SL->{new_sl:.2f}")
                self._persist_state()

            elif etype == "CLOSE_ALL":
                existing = self.engine_tickets.get(eng_name, [])
                if not existing:
                    continue
                closed_ids: list[str] = []
                for tt in list(existing):
                    if self._close_ticket(tt, reason=str((ev.get("wave") or {}).get("close_reason", "close_all"))):
                        closed_ids.append(str(tt.ticket))
                        existing.remove(tt)
                if closed_ids:
                    mode_lbl = "DRY" if self.cfg.dry_run else "MT5 DEMO"
                    notes.append(f"[{mode_lbl}] CLOSE {eng_name} ticket={','.join(closed_ids)}")
                self._persist_state()

        return notes

    def sync_trailing_stops(self, suite: AllWeatherPaperSuite, *, bid: float, ask: float, ts: float) -> int:
        """Push tightened trailing / break-even stops from open strategy baskets to live MT5 tickets."""
        updated = 0
        for eng_name, tickets in list(self.engine_tickets.items()):
            if not tickets:
                continue
            eng = suite.engines.get(eng_name)
            if eng is None or eng.basket is None:
                continue
            target_sl = float(eng.basket.get("stop") or 0.0)
            if target_sl <= 0.0:
                continue
            for tt in tickets:
                if self._modify_ticket_sl(tt, target_sl, bid=bid, ask=ask, ts=ts, force=False):
                    updated += 1
        if updated:
            self._persist_state()
        return updated

    def reconcile_with_broker(self, suite: AllWeatherPaperSuite, *, bid: float, ask: float, ts: float, force: bool = False) -> list[str]:
        """Refresh real MT5 Demo balance/equity & sync any positions already closed by broker SL."""
        now_mono = time.monotonic()
        if not force and (now_mono - self._last_reconcile_mono) < self.cfg.reconcile_interval_sec:
            return []
        self._last_reconcile_mono = now_mono
        notes: list[str] = []

        try:
            acct = self.verified_session_account()
            self._observe_account(acct)
        except DemoSafetyError:
            raise
        except Exception:
            return notes

        if self.cfg.dry_run:
            return notes

        try:
            live_positions = self.bridge.positions()
        except Exception:
            return notes
        live_ids = {int(p.get("ticket") or 0) for p in live_positions}

        changed = False
        for eng_name, tickets in list(self.engine_tickets.items()):
            still_open: list[TrackedTicket] = []
            for tt in tickets:
                # Allow 3s grace right after order open for MT5 position list propagation
                if tt.ticket in live_ids or (ts - tt.opened_ts) < 3.0:
                    still_open.append(tt)
                else:
                    changed = True
            if still_open:
                self.engine_tickets[eng_name] = still_open
            else:
                self.engine_tickets.pop(eng_name, None)
                eng = suite.engines.get(eng_name)
                if eng is not None and eng.basket is not None:
                    suite.close_engine(eng_name, ts=ts, bid=bid, ask=ask, reason="broker_sl_hit")
                    self.broker_sl_reconciles += 1
                    changed = True
                    notes.append(f"[SYNC] {eng_name} closed on MT5 (broker SL) — strategy synced flat")
        if changed:
            self._persist_state()
        return notes

    def close_owned_positions(self, reason: str = "manual_stop") -> int:
        """Close ONLY tracked `aw5:` Demo positions opened by this bot (never touches manual trades)."""
        closed = 0
        for eng_name, tickets in list(self.engine_tickets.items()):
            for tt in list(tickets):
                if self._close_ticket(tt, reason=reason):
                    tickets.remove(tt)
                    closed += 1
            if not tickets:
                self.engine_tickets.pop(eng_name, None)
        self._persist_state()
        return closed
