#!/usr/bin/env python3
"""Basket Auditor — diagnostic reconstruction of Amir's group exits (no signals/SL).

Rebuilds baskets by chaining trades whose ``close_time`` differ by <= ``gap_sec``
(default 5 s), then compares the basket state at *close moments* against
*non-close control moments* inside the same baskets' lifetimes. All features are
computed from M1 bars at/before the snapshot time (no look-ahead).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import amir_stop_loss_auditor as audit  # noqa: E402

PIP_SIZE = 0.1
PIP_VALUE = 10.0


def _signed_lot(row: pd.Series) -> float:
    lot = float(row["lot"])
    return lot if str(row["type"]).upper() == "BUY" else -lot


def _num(value: Any, digits: int) -> float | None:
    """Round a possibly-missing scalar to JSON-safe float|None."""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return None if not np.isfinite(f) else round(f, digits)


def _auc(x: np.ndarray, y: np.ndarray) -> float:
    """Mann-Whitney U AUC for separability of two 1-D distributions."""
    x, y = np.asarray(x, float), np.asarray(y, float)
    x, y = x[np.isfinite(x)], y[np.isfinite(y)]
    if len(x) < 5 or len(y) < 5:
        return float("nan")
    ranks = pd.Series(np.concatenate([x, y])).rank(method="average").to_numpy()
    n1 = len(x)
    u = ranks[:n1].sum() - n1 * (n1 + 1) / 2
    return float(u / (n1 * len(y)))


class BasketAuditor:
    """Reconstruct Amir's baskets and measure pre-exit state vs control state."""

    def __init__(
        self,
        trades: pd.DataFrame,
        candles_m1: pd.DataFrame,
        gap_sec: int = 5,
        pip_size: float = PIP_SIZE,
        pip_value: float = PIP_VALUE,
    ) -> None:
        self.trades = trades.copy().sort_values("close_time").reset_index(drop=True)
        self.trades["open_time"] = pd.to_datetime(self.trades["open_time"], utc=True)
        self.trades["close_time"] = pd.to_datetime(self.trades["close_time"], utc=True)
        self.candles = candles_m1.sort_values("time").reset_index(drop=True)
        self.candles["dt"] = pd.to_datetime(self.candles["time"], unit="s", utc=True)
        self.gap_sec = gap_sec
        self.pip_size = pip_size
        self.pip_value = pip_value
        self._ts = self.candles["time"].to_numpy(dtype=np.int64)
        self._cl = self.candles["close"].to_numpy(dtype=float)
        self._hi = self.candles["high"].to_numpy(dtype=float)
        self._lo = self.candles["low"].to_numpy(dtype=float)

    @staticmethod
    def _signed_lot(row: pd.Series) -> float:
        return _signed_lot(row)

    def _leg_arrays(self, b: pd.DataFrame) -> dict[str, np.ndarray]:
        return {
            "open_s": audit.to_epoch_s(b["open_time"]).astype(np.int64),
            "close_s": audit.to_epoch_s(b["close_time"]).astype(np.int64),
            "entry": b["open_price"].to_numpy(dtype=float),
            "signed_lot": np.array([_signed_lot(r) for _, r in b.iterrows()], dtype=float),
            "pnl": b["pnl"].to_numpy(dtype=float),
            "type": b["type"].to_numpy(),
        }

    def _pnl_at(self, arr: dict[str, np.ndarray], price: float, at_s: int | None = None) -> tuple[float, float, int]:
        """(float PnL USD, profit-leg %, n_open) using legs already open at at_s."""
        m = np.ones(len(arr["entry"]), dtype=bool) if at_s is None else arr["open_s"] <= at_s
        if not m.any():
            return 0.0, float("nan"), 0
        diffs = arr["signed_lot"][m] * (price - arr["entry"][m]) / self.pip_size * self.pip_value
        return float(diffs.sum()), float((diffs > 0).mean() * 100), int(m.sum())

    def _bar_at_or_before(self, at_s: int) -> int | None:
        j = int(np.searchsorted(self._ts, at_s, side="right")) - 1
        return j if j >= 0 else None

    def build_baskets(self) -> tuple[pd.DataFrame, pd.DataFrame]:
        """Return (basket-level table, per-basket pre-close/control snapshot table)."""
        baskets: list[pd.DataFrame] = []
        current: list[pd.Series] = []
        prev_close: pd.Timestamp | None = None
        for _, row in self.trades.iterrows():
            if prev_close is not None and (row["close_time"] - prev_close).total_seconds() > self.gap_sec:
                baskets.append(pd.DataFrame(current))
                current = []
            current.append(row)
            prev_close = row["close_time"]
        if current:
            baskets.append(pd.DataFrame(current))

        basket_rows: list[dict[str, Any]] = []
        snap_rows: list[dict[str, Any]] = []
        for bid, b in enumerate(baskets):
            rec, snaps = self._audit_basket(b, bid)
            basket_rows.append(rec)
            snap_rows.extend(snaps)
        return pd.DataFrame(basket_rows), pd.DataFrame(snap_rows)

    def _audit_basket(self, b: pd.DataFrame, bid: int) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        arr = self._leg_arrays(b)
        first_open_s = int(arr["open_s"].min())
        last_close_s = int(arr["close_s"].max())
        wavg = float(np.average(arr["entry"], weights=np.abs(arr["signed_lot"])))
        net_lot = float(arr["signed_lot"].sum())
        sign = 1.0 if net_lot >= 0 else -1.0
        close_time = b["close_time"].max()
        n_buy = int((b["type"].str.upper() == "BUY").sum())
        n_sell = len(b) - n_buy

        # Path statistics over the basket's lifetime (M1 closes, causal).
        path_j = self._bar_at_or_before(last_close_s)
        i0 = int(np.searchsorted(self._ts, first_open_s, side="left"))
        path_close = self._cl[i0 : path_j + 1] if path_j is not None and path_j >= i0 else np.array([])
        path_lo = self._lo[i0 : path_j + 1] if path_j is not None and path_j >= i0 else np.array([])
        path_hi = self._hi[i0 : path_j + 1] if path_j is not None and path_j >= i0 else np.array([])
        path_ts = self._ts[i0 : path_j + 1] if path_j is not None and path_j >= i0 else np.array([], dtype=np.int64)
        # Mark-to-market of legs that are actually open at each minute (causal).
        path_pnls = (
            np.array([self._pnl_at(arr, float(p), int(t))[0] for p, t in zip(path_close, path_ts, strict=True)])
            if len(path_close) else np.array([])
        )
        # Signed intrabar favorable/adverse excursion vs weighted average entry.
        fav = (sign * (path_hi - wavg) / self.pip_size) if len(path_hi) else np.array([])
        adv = (sign * (wavg - path_lo) / self.pip_size) if len(path_lo) else np.array([])

        rec: dict[str, Any] = {
            "basket_id": bid,
            "close_time": close_time,
            "n": len(b),
            "open_span_min": round((arr["open_s"].max() - first_open_s) / 60.0, 1),
            "duration_median_min": round(float(np.median(arr["close_s"] - arr["open_s"])) / 60.0, 1),
            "net_lot": round(net_lot, 2),
            "n_buy": n_buy,
            "n_sell": n_sell,
            "direction_purity": round(max(n_buy, n_sell) / max(len(b), 1), 3),
            "wavg_entry": round(wavg, 2),
            "entry_range_pips": round(float(arr["entry"].max() - arr["entry"].min()) / self.pip_size, 1),
            "entry_std_pips": round(float(np.std(arr["entry"])) / self.pip_size, 1),
            "realized_pnl": round(float(arr["pnl"].sum()), 2),
            "win_leg_pct": round(float((arr["pnl"] > 0).mean() * 100), 1),
            "close_hour": close_time.hour,
            "close_minute": close_time.minute,
            "close_weekday": close_time.day_name(),
            "basket_mae_usd": round(float(path_pnls.min()), 2) if len(path_pnls) else np.nan,
            "basket_mfe_usd": round(float(path_pnls.max()), 2) if len(path_pnls) else np.nan,
            "basket_mae_pips_vs_wavg": round(float(adv.max()), 1) if len(adv) else np.nan,
            "basket_mfe_pips_vs_wavg": round(float(fav.max()), 1) if len(fav) else np.nan,
        }

        snaps: list[dict[str, Any]] = []
        # Close-moment snapshot: last closed bar strictly before the basket close timestamp.
        j_close = self._bar_at_or_before(last_close_s - 1)
        if j_close is not None and j_close >= i0:
            snaps.append(self._make_snapshot(bid, arr, wavg, sign, j_close, "close"))
        for lag in (5, 15, 30, 60):
            j = self._bar_at_or_before(last_close_s - lag * 60)
            if j is not None and j >= i0:
                snaps.append(self._make_snapshot(bid, arr, wavg, sign, j, f"pre_close_m{lag}"))
        # Control moments: every 10 minutes inside the basket lifetime, at least 90 s away
        # from ANY basket's close (computed globally after building all baskets below).
        for at_s in range(first_open_s + 60, last_close_s - 90, 600):
            j = self._bar_at_or_before(at_s)
            if j is not None and j >= i0:
                snaps.append(self._make_snapshot(bid, arr, wavg, sign, j, "control_candidate"))
        return rec, snaps

    def _make_snapshot(
        self, bid: int, arr: dict[str, np.ndarray], wavg: float, sign: float,
        bar_j: int, tag: str
    ) -> dict[str, Any]:
        p = float(self._cl[bar_j])
        at_s = int(self._ts[bar_j])
        float_pnl, profit_legs, n_open = self._pnl_at(arr, p, at_s)
        # Signed favorable pips of price vs full-basket wavg, and same vs open-leg wavg.
        m = arr["open_s"] <= at_s
        wavg_open = float(np.average(arr["entry"][m], weights=np.abs(arr["signed_lot"][m]))) if m.any() else wavg
        sign_open = 1.0 if arr["signed_lot"][m].sum() >= 0 else -1.0
        return {
            "basket_id": bid,
            "tag": tag,
            "bar_ts": at_s,
            "n_open": n_open,
            "float_pnl_usd": round(float_pnl, 2),
            "profit_legs_pct": round(profit_legs, 1) if n_open else np.nan,
            "price_vs_wavg_pips": round(sign * (p - wavg) / self.pip_size, 1),
            "price_vs_open_wavg_pips": round(sign_open * (p - wavg_open) / self.pip_size, 1),
            "net_lot_open": round(float(arr["signed_lot"][m].sum()), 2),
        }

    @staticmethod
    def _separability(snaps: pd.DataFrame) -> dict[str, Any]:
        """Compare 'close' vs 'control' snapshots on the same observable state features."""
        close = snaps.loc[snaps["tag"] == "close"]
        ctrl = snaps.loc[snaps["tag"] == "control"]
        feats = ["float_pnl_usd", "profit_legs_pct", "price_vs_wavg_pips",
                 "price_vs_open_wavg_pips", "n_open", "net_lot_open"]
        out: dict[str, Any] = {"n_close": len(close), "n_control": len(ctrl), "features": {}}
        for f in feats:
            a = close[f].to_numpy(dtype=float)
            b = ctrl[f].to_numpy(dtype=float)
            out["features"][f] = {
                "close_median": round(float(np.nanmedian(a)), 2) if len(a) else None,
                "control_median": round(float(np.nanmedian(b)), 2) if len(b) else None,
                "auc": round(_auc(a, b), 3),
            }
        return out

    def report(self, data_dir: Path | None = None) -> dict[str, Any]:
        baskets, snaps = self.build_baskets()
        # Mark control candidates that fall within +/- 5 s of any real basket close.
        all_close_s = audit.to_epoch_s(baskets["close_time"]).astype(np.int64)
        snaps.loc[snaps["tag"] == "control_candidate", "tag"] = "control"
        # One row per (basket, minute) to avoid double counting overlapping baskets.
        snaps_all = snaps.drop_duplicates(subset=["basket_id", "bar_ts"]).reset_index(drop=True)
        near_close = np.min(
            np.abs(snaps_all["bar_ts"].to_numpy(dtype=np.int64)[:, None] - all_close_s[None, :]), axis=1
        ) <= self.gap_sec
        # Exclude control snapshots that coincide with ANY real basket close (+-gap_sec).
        snaps = snaps_all.loc[
            snaps_all["tag"].isin(["close", "control"]) & ~(near_close & (snaps_all["tag"] == "control"))
        ].copy()
        sep = self._separability(snaps)

        summary: dict[str, Any] = {
            "gap_sec": self.gap_sec,
            "n_trades": int(len(self.trades)),
            "n_baskets": int(len(baskets)),
            "median_basket_size": float(baskets["n"].median()),
            "max_basket_size": int(baskets["n"].max()),
            "share_trades_in_multi_leg_baskets_pct": round(
                float(baskets.loc[baskets["n"] > 1, "n"].sum() / len(self.trades) * 100), 1
            ),
            "direction_purity": {
                "mean": round(float(baskets["direction_purity"].mean()), 3),
                "median": round(float(baskets["direction_purity"].median()), 3),
                "pct_purity_1_0": round(float((baskets["direction_purity"] >= 0.999).mean() * 100), 1),
                "pct_purity_ge_0_8": round(float((baskets["direction_purity"] >= 0.8).mean() * 100), 1),
            },
            "realized_pnl": {
                "total": round(float(baskets["realized_pnl"].sum()), 2),
                "mean": round(float(baskets["realized_pnl"].mean()), 2),
                "median": round(float(baskets["realized_pnl"].median()), 2),
                "win_pct": round(float((baskets["realized_pnl"] > 0).mean() * 100), 1),
            },
            "basket_mae_usd_median": round(float(baskets["basket_mae_usd"].median()), 2),
            "basket_mfe_usd_median": round(float(baskets["basket_mfe_usd"].median()), 2),
            "basket_mae_pips_vs_wavg_median": round(float(baskets["basket_mae_pips_vs_wavg"].median()), 1),
            "basket_mfe_pips_vs_wavg_median": round(float(baskets["basket_mfe_pips_vs_wavg"].median()), 1),
            "close_hour_counts": {int(k): int(v) for k, v in baskets["close_hour"].value_counts().sort_index().items()},
            "close_minute_top10": {int(k): int(v) for k, v in baskets["close_minute"].value_counts().head(10).items()},
            "close_weekday_counts": {str(k): int(v) for k, v in baskets["close_weekday"].value_counts().items()},
            "pre_close_lags": {
                tag: {
                    "float_pnl_median": _num(snaps_all.loc[snaps_all["tag"] == tag, "float_pnl_usd"].median(), 2),
                    "profit_legs_pct_median": _num(snaps_all.loc[snaps_all["tag"] == tag, "profit_legs_pct"].median(), 1),
                    "price_vs_open_wavg_pips_median": _num(snaps_all.loc[snaps_all["tag"] == tag, "price_vs_open_wavg_pips"].median(), 1),
                }
                for tag in ("pre_close_m60", "pre_close_m30", "pre_close_m15", "pre_close_m5", "close")
                if (snaps_all["tag"] == tag).any()
            },
            "separability": sep,
        }
        if data_dir:
            data_dir.mkdir(parents=True, exist_ok=True)
            baskets.to_csv(data_dir / "baskets.csv", index=False)
            snaps_all.to_csv(data_dir / "basket_snapshots.csv", index=False)
            (data_dir / "basket_audit_summary.json").write_text(
                json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Basket Auditor (diagnostic only)")
    ap.add_argument("--data-dir", type=Path, default=Path(__file__).resolve().parent.parent)
    ap.add_argument("--out-dir", type=Path, default=Path(__file__).resolve().parent.parent / "results" / "basket_audit")
    ap.add_argument("--gap-sec", type=int, default=5)
    args = ap.parse_args(argv)
    trades, _ = audit.load_real_data(args.data_dir)
    m1 = audit.load_m1_charts(args.data_dir)
    ba = BasketAuditor(trades, m1, gap_sec=args.gap_sec)
    summary = ba.report(args.out_dir)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
