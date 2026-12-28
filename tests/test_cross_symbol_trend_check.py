"""Cross-symbol trend check: 1s aggregation, correlation, lead-lag, continuation."""
from __future__ import annotations

import csv
import gzip
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from cross_symbol_trend_check import analyse, load_gold_1s, load_silver_1s, pearson


def test_pearson_perfect_and_noise():
    assert pearson([1.0, 2.0, 3.0], [2.0, 4.0, 6.0]) == 1.0
    assert pearson([1.0], [1.0]) is None
    assert pearson([1.0, 1.0, 1.0], [1.0, 2.0, 3.0]) is None


def test_loaders_aggregate_to_common_seconds(tmp_path):
    gold_dir = tmp_path / "gold"
    gold_dir.mkdir()
    rows = [{"ts": 1704067200 + i, "bid": 100.0 + i, "ask": 100.2 + i} for i in range(5)]
    with gzip.open(gold_dir / "XAUUSD_duka_2024-01-01.jsonl.gz", "wt", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")

    silver_dir = tmp_path / "silver"
    silver_dir.mkdir()
    # three ticks inside second ...200 (last wins), one in ...201, bad row skipped
    with (silver_dir / "2024-01-01.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["timestamp", "askPrice", "bidPrice", "askVolume", "bidVolume"])
        base = 1704067200000
        w.writerow([base + 100, 10.1, 10.0, 1, 1])
        w.writerow([base + 900, 10.3, 10.2, 1, 1])
        w.writerow([base + 1100, 10.5, 10.4, 1, 1])
        w.writerow([base + 1200, -1, -2, 1, 1])

    gold = load_gold_1s(gold_dir, "2024-01-01", "2024-01-01")
    silver = load_silver_1s(silver_dir, "2024-01-01", "2024-01-01")
    assert gold[1704067200] == 100.1
    assert silver[1704067200] == 10.25  # last tick of the second: (10.3+10.2)/2
    assert silver[1704067201] == 10.45


def _series(price_fn, seconds=7200, start=1704067200):
    return {start + i: price_fn(i) for i in range(seconds)}


def test_analyse_detects_silver_leading_gold():
    # silver jumps at t=3600; gold follows 300s later -> lead-lag peak at k=+300
    def silver(i):
        return 50.0 * (1.0 + (0.02 if i >= 3600 else 0.0))

    def gold(i):
        return 2000.0 * (1.0 + (0.01 if i >= 3900 else 0.0))

    rep = analyse(_series(gold), _series(silver))
    assert rep["horizons"]["60"]["corr"] is not None
    lead = rep["leadlag_60s"]["300"]["corr"]
    now = rep["leadlag_60s"]["0"]["corr"]
    assert lead is not None and now is not None
    assert lead > now  # positive peak at +300s, not at 0


def test_analyse_continuation_rates_on_trending_series():
    # steady uptrend in both: trend sign +1, future sign +1 -> continuation 100%
    rep = analyse(_series(lambda i: 2000.0 * math.exp(i * 1e-5)),
                  _series(lambda i: 50.0 * math.exp(i * 1e-5)))
    cont = rep["trend_continuation"]["1200"]
    assert cont["trend_agreement_rate"] == 1.0
    assert cont["base_continuation_rate"] == 1.0
    assert cont["continuation_when_silver_agrees"] == 1.0
