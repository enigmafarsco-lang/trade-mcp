"""OpenCode decision cycles stay advisory and never bypass deterministic guards."""

from __future__ import annotations

from trade_mcp.ai_cycle import build_cycle


def test_context_cycle_requires_a_model_decision(mock_app):
    out = build_cycle(
        mt5=mock_app.mt5,
        cfg=mock_app.cfg,
        symbol="XAUUSD",
        timeframes="M15,H1,H4",
        bars=300,
    )

    assert out["ok"] is True
    assert out["execution_authorized"] is False
    assert out["decision_required"] is True
    assert out["evidence"]["symbol"] == "XAUUSD"
    assert "ai_trade_cycle" in out["next_step"]


def test_valid_model_plan_is_read_only_when_trading_is_disabled(mock_app):
    quote = mock_app.mt5.tick("XAUUSD")
    out = build_cycle(
        mt5=mock_app.mt5,
        cfg=mock_app.cfg,
        symbol="XAUUSD",
        timeframes="M15,H1",
        bars=300,
        action="buy",
        stop_loss=float(quote["ask"]) - 3.0,
        take_profit=float(quote["ask"]) + 6.0,
        risk_percent=0.5,
        confidence=76,
        strategy="trend-following",
        execution_timeframe="M15",
        rationale="higher timeframe alignment",
    )

    validation = out["validation"]
    assert out["ok"] is True
    assert validation["plan_valid"] is True
    assert validation["execution_ready"] is False
    assert validation["execution_authorized"] is False
    assert validation["trading_switch"] == "disabled"
    assert validation["parameters"]["volume"] > 0
    assert validation["parameters"]["reward_risk"] == 2.0
    assert any("trading_disabled" in item for item in validation["blockers"])
    assert validation["plan_blockers"] == []
    assert mock_app.mt5.positions() == []
    assert mock_app.store.list_proposals(limit=10) == []


def test_trading_switch_does_not_authorize_the_read_only_cycle(mock_app):
    mock_app.cfg = mock_app.cfg.with_overrides(allow_trading=True)
    quote = mock_app.mt5.tick("XAUUSD")
    out = build_cycle(
        mt5=mock_app.mt5,
        cfg=mock_app.cfg,
        symbol="XAUUSD",
        action="sell",
        stop_loss=float(quote["bid"]) + 3.0,
        take_profit=float(quote["bid"]) - 6.0,
        risk_percent=0.5,
        confidence=80,
    )

    validation = out["validation"]
    assert validation["plan_valid"] is True
    assert validation["execution_ready"] is True
    assert validation["execution_authorized"] is False
    assert mock_app.mt5.positions() == []
    assert mock_app.store.list_proposals(limit=10) == []


def test_wrong_side_stop_is_a_plan_blocker(mock_app):
    quote = mock_app.mt5.tick("XAUUSD")
    out = build_cycle(
        mt5=mock_app.mt5,
        cfg=mock_app.cfg,
        symbol="XAUUSD",
        action="buy",
        stop_loss=float(quote["ask"]) + 1.0,
        take_profit=float(quote["ask"]) + 3.0,
        risk_percent=0.5,
        confidence=80,
    )

    validation = out["validation"]
    assert validation["plan_valid"] is False
    assert any("stop_wrong_side" in item for item in validation["plan_blockers"])
    assert validation["execution_ready"] is False
    assert mock_app.mt5.positions() == []


def test_risk_above_configured_cap_is_rejected(mock_app):
    quote = mock_app.mt5.tick("XAUUSD")
    out = build_cycle(
        mt5=mock_app.mt5,
        cfg=mock_app.cfg,
        symbol="XAUUSD",
        action="sell",
        stop_loss=float(quote["bid"]) + 3.0,
        take_profit=float(quote["bid"]) - 6.0,
        risk_percent=1.01,
        confidence=80,
    )

    validation = out["validation"]
    assert validation["plan_valid"] is False
    assert any("risk_percent_above_limit" in item for item in validation["plan_blockers"])
    assert validation["parameters"]["volume"] is None


def test_low_confidence_is_rejected_without_creating_a_proposal(mock_app):
    quote = mock_app.mt5.tick("XAUUSD")
    out = build_cycle(
        mt5=mock_app.mt5,
        cfg=mock_app.cfg,
        symbol="XAUUSD",
        action="buy",
        stop_loss=float(quote["ask"]) - 3.0,
        take_profit=float(quote["ask"]) + 6.0,
        risk_percent=0.5,
        confidence=54,
    )

    validation = out["validation"]
    assert validation["plan_valid"] is False
    assert any("confidence_too_low" in item for item in validation["plan_blockers"])
    assert mock_app.store.list_proposals(limit=10) == []


def test_wait_cycle_never_needs_prices_or_proposal(mock_app):
    out = build_cycle(
        mt5=mock_app.mt5,
        cfg=mock_app.cfg,
        symbol="XAUUSD",
        action="wait",
        confidence=30,
        rationale="timeframes disagree",
    )

    validation = out["validation"]
    assert validation["action"] == "wait"
    assert validation["plan_valid"] is True
    assert validation["execution_ready"] is False
    assert validation["execution_authorized"] is False
    assert mock_app.store.list_proposals(limit=10) == []


def test_ai_cycle_tool_is_registered_and_safe(mock_app, monkeypatch):
    import trade_mcp.app as app_mod

    monkeypatch.setattr(app_mod, "_APP", mock_app, raising=False)
    from trade_mcp import server as mcp_server

    quote = mcp_server.symbol_spec("XAUUSD")["quote"]
    context = mcp_server.ai_trade_cycle("XAUUSD", "M15,H1", 250)
    assert context["ok"] is True and context["decision_required"] is True

    plan = mcp_server.ai_trade_cycle(
        "XAUUSD",
        "M15,H1",
        250,
        "buy",
        float(quote["ask"]) - 3.0,
        float(quote["ask"]) + 6.0,
        0.5,
        75,
        "trend-following",
        "M15",
        "test",
    )
    assert plan["ok"] is True
    assert plan["validation"]["execution_authorized"] is False

    import asyncio

    tools = asyncio.run(mcp_server.mcp.list_tools())
    assert "ai_trade_cycle" in {tool.name for tool in tools}
