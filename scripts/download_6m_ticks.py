#!/usr/bin/env python3
"""Download real 6-month XAUUSD ticks from public GitHub dataset via GitHub Blobs API.

Why Blobs API: sandbox egress allows api.github.com/github.com only (not raw.githubusercontent.com).
Source 1: Touhid-HZ/xauusd-tick-data-2026 (Dukascopy public XAUUSD tick feed, UTC ms).
Source 2 (optional validation): enigmafarsco-lang/trade-mcp branch fa14e785 history/2026-1{1,2}/ticks.csv.gz.
Destination: data/ (gitignored, never committed).
"""

from __future__ import annotations

import argparse
import base64
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DUKA = "Touhid-HZ/xauusd-tick-data-2026"


def api(path: str) -> str:
    out = subprocess.run(["gh", "api", path], capture_output=True, text=True, check=True)
    return out.stdout


def download_blob(repo: str, blob_sha: str, dest: Path) -> None:
    if dest.exists() and dest.stat().st_size > 0:
        print(f"[skip] {dest.name} ({dest.stat().st_size:,} bytes)")
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw = api(f"repos/{repo}/git/blobs/{blob_sha}")
    b64 = json.loads(raw)["content"]
    data = base64.b64decode(b64)
    dest.write_bytes(data)
    print(f"[ok]   {dest.name} ({len(data):,} bytes)", flush=True)


def tree_map(repo: str, ref: str | None = None) -> dict[str, str]:
    url = f"repos/{repo}/git/trees/{ref or 'HEAD'}?recursive=1"
    return {x["path"]: x["sha"] for x in json.loads(api(url)).get("tree", [])
            if x.get("type") == "blob"}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--weeks", default="27-51")
    ap.add_argument("--alpari-validation", action="store_true")
    args = ap.parse_args()
    a, b = (int(x) for x in args.weeks.split("-"))
    tm = tree_map(DUKA)
    dest_dir = ROOT / "data" / "dukascopy_2026"
    total = 0
    for w in range(a, b + 1):
        name = f"data/tick/XAUUSD_2026_w{w:02d}.csv.gz"
        if name not in tm:
            print(f"[missing] {name}", file=sys.stderr)
            continue
        download_blob(DUKA, tm[name], dest_dir / Path(name).name)
        total += 1
    if args.alpari_validation:
        refs = subprocess.check_output(["git", "ls-remote", "--heads", "origin"], text=True)
        sha = next(line.split("\t")[0] for line in refs.splitlines()
                   if line.endswith("refs/heads/arena/fa14e785-trade-mcp"))
        am = tree_map("enigmafarsco-lang/trade-mcp", sha)
        for m in ("11", "12"):
            name = f"history/2026-{m}/ticks.csv.gz"
            download_blob("enigmafarsco-lang/trade-mcp", am[name],
                          ROOT / "data" / "alpari_ticks" / f"alpari_2026-{m}_ticks.csv.gz")
            total += 1
    print(f"[done] {total} files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
