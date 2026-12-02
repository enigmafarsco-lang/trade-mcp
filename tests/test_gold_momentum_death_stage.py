"""GOLD DEMO shadow knobs: byte-identical defaults, env-scoped override."""

from trade_mcp.m5_candle_trend_engine import build_m5_pullback_config


def test_gold_defaults_unchanged(monkeypatch):
    monkeypatch.delenv("TRADE_MCP_GOLD_M5_COUNTER_STREAK", raising=False)
    monkeypatch.delenv("TRADE_MCP_GOLD_M5_ATR_LEN", raising=False)
    cfg = build_m5_pullback_config(symbol="XAUUSD_i", risk_multiplier=2.0)
    assert cfg.counter_streak_exit_bars == 5
    assert cfg.atr_len == 10


def test_env_override_applies_to_gold_only(monkeypatch):
    monkeypatch.setenv("TRADE_MCP_GOLD_M5_COUNTER_STREAK", "3")
    monkeypatch.setenv("TRADE_MCP_GOLD_M5_ATR_LEN", "6")
    gold = build_m5_pullback_config(symbol="XAUUSD_i", risk_multiplier=2.0)
    assert gold.counter_streak_exit_bars == 3
    assert gold.atr_len == 6
    us30 = build_m5_pullback_config(symbol="US30_i", risk_multiplier=2.0)
    assert us30.counter_streak_exit_bars == 5
    assert us30.atr_len == 10
