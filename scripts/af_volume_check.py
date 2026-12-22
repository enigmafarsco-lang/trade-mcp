"""Does the quoted-volume imbalance in the raw ticks predict direction?

Reads the weekly CSVs (timestamp,ask,bid,ask_volume,bid_volume) and prints the
AUC of the last W ticks' imbalance against the sign of the next H ticks' move
on non-overlapping targets (0.5 = no information).

  .venv/bin/python scripts/af_volume_check.py /tmp/cfar_cache/weekly/XAUUSD_2026_w3[678].csv.gz
"""
from __future__ import annotations

import gzip
import sys
from array import array

import numpy as np


def load(paths):
    ask, bid, av, bv = array("d"), array("d"), array("d"), array("d")
    for path in paths:
        with gzip.open(path, "rb") as fh:
            next(fh)
            for line in fh:
                p = line.split(b",")
                ask.append(float(p[1]))
                bid.append(float(p[2]))
                av.append(float(p[3]))
                bv.append(float(p[4]))
    return tuple(np.frombuffer(x, dtype=np.float64) for x in (ask, bid, av, bv))


def auc(score, truth):
    rank = np.empty(len(score))
    rank[np.argsort(score, kind="stable")] = np.arange(1, len(score) + 1)
    pos = truth.sum()
    return float((rank[truth > 0].sum() - pos * (pos + 1) / 2) / (pos * (len(truth) - pos)))


def main(paths) -> int:
    ask, bid, av, bv = load(paths)
    mid = (ask + bid) / 2
    cum_imb = np.concatenate(([0.0], np.cumsum((bv - av) / (bv + av + 1e-12))))
    print(f"{len(mid)} ticks")
    for width in (10, 100, 1000):
        for ahead in (10, 100, 1000):
            i = np.arange(1000, len(mid) - ahead - 1, ahead)
            signal = (cum_imb[i + 1] - cum_imb[i + 1 - width]) / width
            move = mid[i + ahead] - mid[i]
            keep = move != 0
            print(f"W={width:4d} H={ahead:4d} n={keep.sum():7d} AUC={auc(signal[keep], (move[keep] > 0) * 1.0):.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
