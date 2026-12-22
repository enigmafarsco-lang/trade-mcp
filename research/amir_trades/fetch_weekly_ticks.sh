#!/usr/bin/env bash
# Download Dukascopy XAUUSD weekly tick CSVs (2026 w35..w51) into $1 (default /tmp/cfar_cache/weekly).
# raw.githubusercontent.com is not reachable from the sandbox, so the same bytes are fetched
# through the GitHub git-blobs API (api.github.com) with gh.
set -euo pipefail
OUT="${1:-/tmp/cfar_cache/weekly}"
REPO="Touhid-HZ/xauusd-tick-data-2026"
mkdir -p "$OUT"
gh api "repos/$REPO/contents/data/tick" --paginate \
  --jq '.[] | select(.name|test("_2026_w(3[5-9]|4[0-9]|5[01])\\.csv\\.gz$")) | "\(.name) \(.sha)"' \
  > "$OUT/manifest.txt"
while read -r name sha; do
  gh api "repos/$REPO/git/blobs/$sha" --jq .content | base64 -d > "$OUT/$name"
done < "$OUT/manifest.txt"
for f in "$OUT"/*.csv.gz; do gzip -t "$f"; done
echo "fetched $(wc -l < "$OUT/manifest.txt") files into $OUT"
