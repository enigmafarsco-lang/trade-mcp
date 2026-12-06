"""A safe contract for OpenCode-driven trading decisions.

OpenCode is the decision-maker here; this module is deliberately not an LLM
client.  It turns one model decision into a fresh, broker-aware, read-only
validation result.  The existing ``propose_order`` -> human confirmation flow
remains the only path that can send an order.
"""

from __future__ import annotations

import math
import time
import uuid
from typing import Any

from .analysis import analyze_symbol
from .config import VALID_TIMEFRAMES, Config
from .risk import lots_for_risk, reward_risk, validate_order

# A low-confidence model answer should become WAIT rather than a trade draft.
# This is intentionally independent of the broker risk caps.
MIN_CONFIDENCE = 55.0


def _number(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
        return number if math.isfinite(number) else default
    except (TypeError, ValueError):
        return default


def _finite(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def _rounded(value: float, digits: int) -> float:
    return round(float(value), max(0, int(digits)))


def _issue(severity: str, code: str, message: str) -> dict[str, str]:
    return {"severity": severity, "code": code, "message": message}


def _blocker_text(issues: list[dict[str, str]]) -> list[str]:
    return [f"{item['code']}: {item['message']}" for item in issues if item.get("severity") == "blocker"]


def _execution_blockers(issues: list[dict[str, str]]) -> list[str]:
    """Return blockers which are about the plan, not the global execution switch."""
    return [
        f"{item['code']}: {item['message']}"
        for item in issues
        if item.get("severity") == "blocker" and item.get("code") != "trading_disabled"
    ]


def _live_entry(tick: dict[str, Any], side: str) -> float:
    key, fallback = ("ask", "bid") if side == "buy" else ("bid", "ask")
    return float(tick.get(key) or tick.get(fallback) or 0.0)


def validate_ai_plan(
    *,
    mt5,
    cfg: Config,
    symbol: str,
    side: str,
    stop_loss: float | None,
    take_profit: float | None,
    risk_percent: float,
    confidence: float,
    strategy: str = "",
    execution_timeframe: str = "",
    rationale: str = "",
    cycle_id: str | None = None,
) -> dict[str, Any]:
    """Validate model-selected direction and prices without creating a proposal.

    ``side`` is the model's action (``buy`` or ``sell``).  The entry is always
    read again from the broker quote; an AI-supplied entry is never trusted for
    a market order.  The returned result is advisory only.
    """
    cycle_id = cycle_id or uuid.uuid4().hex[:12]
    side = str(side or "").strip().lower()
    issues: list[dict[str, str]] = []
    if side not in {"buy", "sell"}:
        issues = [_issue("blocker", "bad_action", "action must be 'buy' or 'sell'")]
        return {
            "ok": False,
            "cycle_id": cycle_id,
            "execution_authorized": False,
            "plan_valid": False,
            "execution_ready": False,
            "action": side or None,
            "issues": issues,
            "blockers": _blocker_text(issues),
        }

    symbol = mt5.resolve_symbol(symbol or cfg.default_symbol)
    info = mt5.symbol_info(symbol, fresh=True)
    tick = mt5.tick(symbol)
    account = mt5.account_info(fresh=True)
    positions = mt5.positions()
    digits = int(float(info.get("digits") or 2))
    entry = _live_entry(tick, side)

    try:
        risk = float(risk_percent)
    except (TypeError, ValueError):
        risk = -1.0
    try:
        confidence_value = float(confidence)
    except (TypeError, ValueError):
        confidence_value = -1.0

    if not _finite(stop_loss) or float(stop_loss) <= 0:
        issues.append(_issue("blocker", "bad_stop_loss", "a finite positive stop_loss is required"))
    if not _finite(take_profit) or float(take_profit) <= 0:
        issues.append(_issue("blocker", "bad_take_profit", "a finite positive take_profit is required"))
    if not math.isfinite(risk) or risk <= 0:
        issues.append(_issue("blocker", "bad_risk_percent", "risk_percent must be greater than zero"))
    elif risk > float(cfg.max_risk_percent):
        issues.append(
            _issue(
                "blocker",
                "risk_percent_above_limit",
                f"risk_percent {risk:.4g} exceeds the configured limit {cfg.max_risk_percent:.4g}",
            )
        )
    if not math.isfinite(confidence_value) or not 0 <= confidence_value <= 100:
        issues.append(_issue("blocker", "bad_confidence", "confidence must be between 0 and 100"))
    elif confidence_value < MIN_CONFIDENCE:
        issues.append(
            _issue(
                "blocker",
                "confidence_too_low",
                f"confidence {confidence_value:.0f}% is below the {MIN_CONFIDENCE:.0f}% cycle minimum",
            )
        )

    if execution_timeframe:
        execution_timeframe = str(execution_timeframe).strip().upper()
        if execution_timeframe not in VALID_TIMEFRAMES:
            issues.append(
                _issue(
                    "blocker",
                    "bad_execution_timeframe",
                    f"execution_timeframe must be one of {', '.join(VALID_TIMEFRAMES)}",
                )
            )
    if strategy and len(str(strategy)) > 64:
        issues.append(_issue("blocker", "strategy_too_long", "strategy must be at most 64 characters"))
    if rationale and len(str(rationale)) > 1000:
        issues.append(_issue("warning", "rationale_truncated", "rationale is limited to 1000 characters"))
        rationale = str(rationale)[:1000]

    stop = _number(stop_loss)
    target = _number(take_profit)
    sizing: dict[str, Any] | None = None
    margin: float | None = None
    if entry and stop and math.isfinite(risk) and risk > 0 and risk <= float(cfg.max_risk_percent):
        equity = _number(account.get("equity") or account.get("balance"))
        if equity <= 0:
            issues.append(_issue("blocker", "account_unavailable", "account equity is not available for sizing"))
        if equity > 0:
            sizing = lots_for_risk(
                balance=equity,
                risk_percent=risk,
                entry=entry,
                stop=stop,
                info=info,
                max_lot=cfg.max_lot,
            )
            if not sizing.get("ok"):
                issues.append(_issue("blocker", "sizing_failed", str(sizing.get("error"))))
            try:
                if sizing.get("ok"):
                    margin = float(mt5.calc_order(symbol, side, sizing["volume"]).get("margin") or 0.0)
            except Exception:  # broker margin is useful context, not a reason to bypass validation
                margin = None

            issues.extend(
                _issue("warning", "sizing", str(note))
                for note in (sizing or {}).get("warnings", [])
            )

            issues.extend(
                validate_order(
                    cfg=cfg,
                    info=info,
                    symbol=symbol,
                    side=side,
                    volume=float((sizing or {}).get("volume") or 0.0),
                    entry=entry,
                    stop=stop,
                    take_profit=target,
                    account=account,
                    open_positions=positions,
                    margin_required=margin,
                )
            )

    # If an earlier field error prevented the sizing branch, still expose the
    # broker/config issues that can be checked without doing arithmetic.
    if not entry:
        issues.append(_issue("blocker", "quote_unavailable", "the broker did not return a usable entry quote"))

    plan_blockers = _execution_blockers(issues)
    plan_valid = not plan_blockers
    trading_enabled = bool(cfg.allow_trading)
    execution_ready = plan_valid and trading_enabled
    stop_outcome = {
        "entry": _rounded(entry, digits) if entry else None,
        "stop_loss": _rounded(stop, digits) if stop else None,
        "take_profit": _rounded(target, digits) if target else None,
        "reward_risk": reward_risk(entry, stop, target) if entry and stop and target else None,
    }
    result: dict[str, Any] = {
        "ok": True,
        "cycle_id": cycle_id,
        "execution_authorized": False,
        "action": side,
        "symbol": symbol,
        "strategy": str(strategy or "")[:64],
        "execution_timeframe": execution_timeframe or None,
        "confidence": round(confidence_value, 2),
        "rationale": rationale or None,
        "market": {
            "bid": tick.get("bid"),
            "ask": tick.get("ask"),
            "entry_source": "broker_ask" if side == "buy" else "broker_bid",
            "spread_points": info.get("spread_points") or info.get("spread"),
        },
        "parameters": {
            **stop_outcome,
            "risk_percent": round(risk, 4) if math.isfinite(risk) else None,
            "volume": (sizing or {}).get("volume"),
            "risk_amount": (sizing or {}).get("actual_risk"),
            "margin_required": margin,
        },
        "sizing": sizing,
        "issues": issues,
        "plan_valid": plan_valid,
        "execution_ready": execution_ready,
        "blockers": _blocker_text(issues),
        "plan_blockers": plan_blockers,
        "trading_switch": "enabled" if trading_enabled else "disabled",
    }
    if not trading_enabled and plan_valid:
        result["next_step"] = (
            "Advisory only: keep TRADE_MCP_ALLOW_TRADING=false. If the user wants a "
            "draft, call propose_order with these exact parameters; never call "
            "confirm_proposal without explicit approval of that proposal."
        )
    elif plan_valid:
        result["next_step"] = (
            "Call propose_order with the exact side, symbol, risk_percent, stop_loss and "
            "take_profit above. Show its preview and wait for explicit human approval."
        )
    else:
        result["next_step"] = "Do not propose or execute this plan. Fix the plan blockers or choose wait."
    return result


def build_cycle(
    *,
    mt5,
    cfg: Config,
    symbol: str | None = None,
    timeframes: str | None = None,
    bars: int = 400,
    action: str = "",
    stop_loss: float | None = None,
    take_profit: float | None = None,
    risk_percent: float = 0.5,
    confidence: float = 0.0,
    strategy: str = "",
    execution_timeframe: str = "",
    rationale: str = "",
) -> dict[str, Any]:
    """Run one evidence -> model decision -> validation cycle.

    With an empty ``action`` this is a read-only context request for OpenCode.
    Supplying a decision runs the same fresh market read and validates that
    decision, but still never creates a proposal or talks to ``OrderSend``.
    """
    cycle_id = uuid.uuid4().hex[:12]
    tfs = cfg.normalise_timeframes(timeframes or None)
    evidence = analyze_symbol(
        mt5=mt5,
        cfg=cfg,
        symbol=symbol or None,
        timeframes=tfs,
        bars_count=max(120, min(int(bars), 1000)),
        risk_percent=risk_percent,
    )
    if not evidence.get("ok"):
        return {
            "ok": False,
            "cycle_id": cycle_id,
            "execution_authorized": False,
            "error": evidence.get("error", "analysis_failed"),
            "message": "market evidence could not be built; no model decision was validated",
            "evidence": evidence,
        }

    out: dict[str, Any] = {
        "ok": True,
        "cycle_id": cycle_id,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "execution_authorized": False,
        "decision_required": not bool(str(action or "").strip()),
        "evidence": evidence,
        "decision": {
            "action": str(action or "").strip().lower() or None,
            "strategy": strategy or None,
            "execution_timeframe": execution_timeframe or None,
            "confidence": confidence if action else None,
            "parameters": {
                "stop_loss": stop_loss,
                "take_profit": take_profit,
                "risk_percent": risk_percent,
            },
        },
    }
    selected_action = str(action or "").strip().lower()
    if not selected_action:
        out["next_step"] = (
            "OpenCode must interpret the evidence and choose buy, sell, or wait. "
            "If choosing buy/sell, call ai_trade_cycle again with explicit stop_loss, "
            "take_profit, risk_percent, confidence, strategy and execution_timeframe."
        )
        return out

    if selected_action == "wait":
        validation = {
            "ok": True,
            "cycle_id": cycle_id,
            "execution_authorized": False,
            "action": "wait",
            "symbol": evidence.get("symbol"),
            "strategy": strategy or None,
            "execution_timeframe": execution_timeframe or None,
            "confidence": confidence,
            "rationale": rationale or None,
            "plan_valid": True,
            "execution_ready": False,
            "issues": [],
            "blockers": [],
            "next_step": "No order action. Wait for a new closed-candle cycle or new evidence.",
        }
        out["validation"] = validation
        out["decision_required"] = False
        out["next_step"] = validation["next_step"]
        return out

    validation = validate_ai_plan(
        mt5=mt5,
        cfg=cfg,
        symbol=str(symbol or cfg.default_symbol),
        side=action,
        stop_loss=stop_loss,
        take_profit=take_profit,
        risk_percent=risk_percent,
        confidence=confidence,
        strategy=strategy,
        execution_timeframe=execution_timeframe,
        rationale=rationale,
        cycle_id=cycle_id,
    )
    out["validation"] = validation
    out["decision_required"] = False
    out["next_step"] = validation.get("next_step")
    return out
