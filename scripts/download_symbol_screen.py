#!/usr/bin/env python3
"""Download real M1 bars with spread for FROZEN_V2 cross-symbol screening.

Sandbox egress allows GitHub APIs only, so we fetch blobs via `gh api` from a
public GitHub dataset (Exness-MT5Trial17 M1 exports, 100k bars per symbol,
Aug–Nov 2026, tab-separated with <SPREAD> in broker points).  No local MT5,
no Alpari path is used.

Destination: data/symbol_screen/ (gitignored, never committed).
"""

from __future__ import annotations

import argparse
import base64
import csv
import gzip
import io
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / "data" / "symbol_screen"
REPO = "ankushchhajed7-cmd/INVESTOR-ID"
# Phase-1 six candidates plus fiat conversion pairs; --all downloads every FX
# pair present in the dataset (plus XAUUSD for r_gold calibration).
CORE = ["XAUUSD", "EURGBP", "AUDNZD", "EURUSD", "USDCAD", "AUDUSD", "GBPUSD",
        "NZDUSD", "GBPUSD"]
EXCLUDE = {"US30"}       # equity index CFD, not a forex pair


def api(path: str) -> dict:
    out = subprocess.run(["gh", "api", path], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def blob_bytes(sha: str) -> bytes:
    return base64.b64decode(api(f"repos/{REPO}/git/blobs/{sha}")["content"])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--all", action="store_true",
                    help="download every forex pair in the dataset + XAUUSD")
    args = ap.parse_args()

    DEST.mkdir(parents=True, exist_ok=True)
    tree = api(f"repos/{REPO}/git/trees/HEAD?recursive=1")["tree"]
    tm = {x["path"]: x["sha"] for x in tree if x.get("type") == "blob"}
    available = sorted(
        p.split("/")[-1].replace("m_M1.json", "")
        for p in tm if p.startswith("data/m1/") and p.endswith("m_M1.json")
        and p.split("/")[-1].replace("m_M1.json", "") not in EXCLUDE
    )
    wanted = available if args.all else sorted(set(CORE) & set(available))
    manifest = {"source_repo": REPO, "source_branch": "HEAD",
                "source_folder": "data/m1", "server": "Exness-MT5Trial17",
                "scope": "all_forex" if args.all else "core",
                "symbols": {}}
    for sym in wanted:
        meta_path = f"data/m1/{sym}m_M1.json"
        gz_path = f"data/m1/{sym}m_M1.csv.gz"
        if meta_path not in tm or gz_path not in tm:
            print(f"[MISS] {sym}: missing {meta_path} or {gz_path}", file=sys.stderr)
            continue
        meta = json.loads(blob_bytes(tm[meta_path]).decode("utf-8"))
        raw = gzip.decompress(blob_bytes(tm[gz_path])).decode("utf-8")
        out_path = DEST / f"{sym}_m1.csv.gz"
        with gzip.open(out_path, "wt", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["time", "open", "high", "low", "close", "spread"])
            reader = csv.DictReader(io.StringIO(raw), delimiter="\t")
            for row in reader:
                dt = f"{row['<DATE>'].replace('.', '-')} {row['<TIME>']}"
                w.writerow([dt, row["<OPEN>"], row["<HIGH>"], row["<LOW>"],
                            row["<CLOSE>"], row["<SPREAD>"]])
        meta["blob_sha"] = tm[gz_path]
        meta["local_file"] = out_path.name
        (DEST / f"{sym}_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        manifest["symbols"][sym] = {
            "file": out_path.name, "blob_sha": tm[gz_path],
            "from": meta["from"], "to": meta["to"], "bars": meta["bars"],
            "point": meta["point"], "digits": meta["digits"],
            "contract": meta["contract"], "server": meta["server"],
        }
        print(f"[OK] {sym:7s} {meta['bars']:>7d} bars  "
              f"{meta['from']} -> {meta['to']}  point={meta['point']}", flush=True)
    (DEST / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"[done] {len(manifest['symbols'])} symbols -> {DEST}")
    return 0 if set(manifest["symbols"]) == set(wanted) else 1


if __name__ == "__main__":
    raise SystemExit(main())
