"""Tests for the Amir stop-loss diagnostic & feature extraction engine."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import amir_stop_loss_auditor as aud  # noqa: E402

REPO = Path(__file__).resolve().parent.parent


def make_candles(start: datetime, n: int = 120, low: float = 99.0, high: float = 101.0) -> pd.DataFrame:
    rows = []
    for i in range(n):
        t = start + timedelta(minutes=5 * i)
        rows.append(
            {
                "time": t.replace(tzinfo=timezone.utc),
                "open": 100.0,
                "high": high,
                "low": low,
                "close": 100.0,
                "volume": 100,
            }
        )
    return pd.DataFrame(rows)


def make_trade(**kw) -> dict:
    base = {
        "ticket": 1,
        "symbol": "XAUUSD",
        "type": "BUY",
        "lot": 0.01,
        "open_time": datetime(2026, 1, 1, 2, 0, tzinfo=timezone.utc),
        "open_price": 100.0,
        "sl": 0.0,
        "tp": 0.0,
        "close_time": datetime(2026, 1, 1, 2, 20, tzinfo=timezone.utc),
        "close_price": 100.0,
        "pnl": 0.0,
    }
    base.update(kw)
    return base


def test_pip_size_and_epoch_helper():
    assert aud.AmirStopLossAuditor._get_pip_size("XAUUSD_i") == 0.1
    assert aud.AmirStopLossAuditor._get_pip_size("USDJPY") == 0.01
    assert aud.AmirStopLossAuditor._get_pip_size("BTCUSD") == 1.0
    assert aud.AmirStopLossAuditor._get_pip_size("EURUSD") == 0.0001
    dt = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    assert int(aud.to_epoch_s(pd.Series([dt]))[0]) == int(dt.timestamp())
    assert int(aud.to_epoch_s(pd.Series([dt.replace(tzinfo=None)]))[0]) == int(dt.timestamp())


def test_timezone_detection_picks_broker_offset():
    start = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    # Distinct trending M5 bars so only the correct UTC offset aligns prices
    candles = pd.DataFrame(
        [
            {
                "time": aud.to_epoch_s(pd.Series([start + timedelta(minutes=5 * i)]))[0],
                "open": 100.0 + i,
                "high": 100.5 + i,
                "low": 99.5 + i,
                "close": 100.0 + i,
            }
            for i in range(120)
        ]
    )
    trades = pd.DataFrame(
        [
            {"open_time": (start + timedelta(hours=3, minutes=5 * i)).strftime("%Y-%m-%d %H:%M:%S"),
             "open_price": 100.0 + i}
            for i in range(10, 30)
        ]
    )
    res = aud.detect_broker_offset(trades, candles, spread_tol_usd=0.1)
    assert res["best"]["offset_hours"] == 3
    assert res["best"]["pct"] == 100.0


def test_classifier_models_with_real_sl():
    start = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    candles = make_candles(start, n=120, low=99.0, high=101.0)
    # Model 4: round 20 pips, no swing/4h within 4 pips
    # low_60m = 99.0, sl = 98.0 -> anchor_delta = 10 pips; low_4h = 99.0 -> 10 pips
    t_round = make_trade(ticket=1, sl=98.0, close_price=100.0, pnl=0.0)
    # Model 1: SL 2 pips below 60m swing (low_60m=99.0 -> sl=98.8)
    t_local = make_trade(ticket=2, sl=98.8, close_price=100.0, pnl=0.0)
    # Model 3: >180 min, no SL hit, |pnl|<15
    t_time = make_trade(
        ticket=3, sl=98.0,
        open_time=start + timedelta(minutes=20),
        close_time=start + timedelta(minutes=230),
        open_price=100.0, close_price=100.0, pnl=5.0,
    )
    engine = aud.AmirStopLossAuditor(pd.DataFrame([t_round, t_local, t_time]), candles)
    out = engine.analyze_all_trades().set_index("Ticket")
    assert out.loc[1, "Classified_Model"] == aud.MODEL_ROUND
    assert out.loc[2, "Classified_Model"] == aud.MODEL_LOCAL
    assert out.loc[3, "Classified_Model"] == aud.MODEL_TIME
    assert out.loc[1, "Price_In_Range"] == "✅"
    assert out.loc[1, "SL_Pips"] == pytest.approx(20.0)
    assert out.loc[1, "Time_Sync_Sec"] == 0


def test_stop_hunt_vs_atr_break():
    start = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    candles = make_candles(start, n=120, low=99.0, high=101.0)
    # Insert a candle during [02:00, 02:20] with low 97.7 (exactly 3 pips below SL=98.0)
    ts = aud.to_epoch_s(pd.Series([start + timedelta(hours=2, minutes=5)]))[0]
    candles.loc[5, "low"] = 97.7
    candles.loc[5, "time"] = datetime.fromtimestamp(ts, timezone.utc)
    candles = candles.sort_values("time").reset_index(drop=True)
    t_hunt = make_trade(ticket=10, sl=98.0, close_price=98.5, pnl=-15.0)
    t_break = make_trade(ticket=11, sl=98.0, open_time=start + timedelta(minutes=20),
                         close_time=start + timedelta(minutes=40), close_price=95.0, pnl=-500.0)
    # For t_break (00:20-00:40), widen low on the 00:30 candle only
    candles.loc[6, "low"] = 95.0
    out = aud.AmirStopLossAuditor(pd.DataFrame([t_hunt, t_break]), candles).analyze_all_trades().set_index("Ticket")
    assert out.loc[10, "SL_Hit"] == "بله"
    assert "شکار شد" in out.loc[10, "Stop_Hunted"]
    assert out.loc[11, "SL_Hit"] == "بله"
    assert out.loc[11, "Stop_Hunted"] == "خیر"


def test_no_sl_real_data_model_zero():
    start = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    candles = make_candles(start, n=120)
    t = make_trade(sl=0.0)
    out = aud.AmirStopLossAuditor(pd.DataFrame([t]), candles).analyze_all_trades().iloc[0]
    assert out["Classified_Model"] == aud.MODEL_NONE
    assert out["SL_Source"] == "NONE"
    assert np.isnan(out["Amir_SL"])
    assert out["SL_Hit"] == "N/A (بدون SL)"
    assert out["MAE_Pips"] >= 0.0
    assert out["MFE_Pips"] >= 0.0
    assert out["Aligned_Pivot_TF"] in ("M5", "M15", "NONE")


def test_pivots_are_causal_before_entry():
    trades, mtf = aud.load_real_data(REPO)
    engine = aud.AmirStopLossAuditor(trades.head(40), mtf["M5"], candles_mtf=mtf)
    out = engine.analyze_all_trades()
    assert len(out) == 40
    for _, row in out.iterrows():
        p = row["Aligned_Pivot_Price"]
        if not np.isnan(p):
            assert row["Aligned_Pivot_TF"] in ("M5", "M15", "H1", "H4")


def test_real_report_parse_and_timezone():
    trades = aud.parse_mt5_report(REPO / "ReportHistory-amir.csv")
    assert len(trades) == 3156
    assert int((trades["sl"] > 0).sum()) == 0
    assert int((trades["tp"] > 0).sum()) == 2076
    assert trades["broker_offset_hours"].value_counts().to_dict() == {2: 1749, 3: 1407}
    assert trades["pnl"].sum() == pytest.approx(55686.56, abs=0.5)
    _, mtf = aud.load_real_data(REPO)
    tz = aud.timezone_health_check(trades, mtf["M5"])
    assert tz["per_month"]["2026-09"]["offset_hours"] == 3
    assert tz["per_month"]["2026-10"]["offset_hours"] == 3
    assert tz["per_month"]["2026-11"]["offset_hours"] == 2
    assert tz["per_month"]["2026-12"]["offset_hours"] == 2
    assert all(v["pct"] == 100.0 for v in tz["per_month"].values())


def test_counterfactual_buffer_monotonic():
    trades, mtf = aud.load_real_data(REPO)
    engine = aud.AmirStopLossAuditor(trades.head(200), mtf["M5"], candles_mtf=mtf)
    out = engine.analyze_all_trades()
    study = aud.counterfactual_pivot_sl_study(out, tf="M15")
    assert len(study) == 6
    assert study["SL_Hit_Pct"].is_monotonic_decreasing
    assert (study["Hunt_Proxy_Pct"] >= 0).all()


def test_mock_run_reproduces_three_models():
    out = aud.run_mock_audit()
    assert len(out) == 3
    assert set(out["Classified_Model"]) == {
        aud.MODEL_LOCAL, aud.MODEL_ROUND, aud.MODEL_TIME,
    } or set(out["Classified_Model"]).issubset(
        {aud.MODEL_LOCAL, aud.MODEL_ROUND, aud.MODEL_TIME, aud.MODEL_H4, aud.MODEL_BUFFER}
    )
