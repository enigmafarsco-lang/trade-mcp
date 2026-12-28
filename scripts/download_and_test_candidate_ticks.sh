#!/usr/bin/env bash
# Download Dukascopy tick CSVs (2026) for the candidate symbols from the
# public esmaeil999 GitHub releases, then run the one-month (Aug 2026)
# tick-second tests vs gold (data/xau_1s_2026-06_12) with
# scripts/cross_symbol_tick_candidates_check.py.
#
# Why this runs on the laptop and not in the sandbox: GitHub *release assets*
# are served from release-assets.githubusercontent.com, which the sandbox
# egress blocks (SSL EOF). On a normal connection they download fine.
# Gold itself came from scripts/prepare_xau_1s.py, which mirrors weekly
# Dukascopy CSV.GZ *blobs* (api.github.com) from Touhid-HZ/xauusd-tick-data-2026
# and converts them to 1-second files - that path works everywhere.
#
# Usage:
#   bash scripts/download_and_test_candidate_ticks.sh [download_dir]
#   download_dir defaults to ~/candidate_ticks_2026
# Env:
#   SKIP_DOWNLOAD=1      only run tests on already-downloaded CSVs
#   SYMBOLS="GBPUSD USDJPY"   only these symbols
#   DRY_RUN=1            print what would happen, download nothing
#
# Output: <download_dir>/results_2026-08.txt (send this back) + per-symbol JSON.
set -uo pipefail

DL_DIR="${1:-$HOME/candidate_ticks_2026}"
GOLD_DIR="data/xau_1s_2026-06_12/XAUUSD_duka"
RESULTS="$DL_DIR/results_2026-08.txt"
mkdir -p "$DL_DIR"

# SYMBOL|owner/repo|release tag|expected sign vs gold (+1 same, -1 inverse)
SPECS=(
  "EURUSD|esmaeil999/eurusd|ticks-EURUSD-2026|1"
  "GBPUSD|esmaeil999/download-dukascopy-GBPUSD-tick-data|gbpusd-ticks-2026-01-01-to-2026-09-01|1"
  "USDJPY|esmaeil999/Download-USDJPY-Dukascopy-Tickdata|usdjpy-ticks-2026-01-01-to-2026-09-01|-1"
  "AUDUSD|esmaeil999/download-dukascopy-AUDUSD-tick-data|audusd-ticks-2026-01-01-to-2026-09-01|1"
  "USDCAD|esmaeil999/download-dukascopy-USDCAD-tick-data|usdcad-ticks-2026-01-01-to-2026-09-01|-1"
  "USDCHF|esmaeil999/download-dukascopy-USDCHF-tick-data|usdchf-ticks-2026-01-01-to-2026-09-01|-1"
)

if [ ! -d "$GOLD_DIR" ]; then
  echo "Gold 1s data not found at $GOLD_DIR" >&2
  echo "Prepare August 2026 first:" >&2
  echo "  python3 scripts/prepare_xau_1s.py --month 2026-08 --out-dir data/xau_1s_2026-06_12" >&2
  exit 1
fi

download_zip() { # repo tag dest_zip
  local repo="$1" tag="$2" dest="$3"
  if [ "${DRY_RUN:-0}" = "1" ]; then echo "DRY: download $repo@$tag -> $dest"; return 0; fi
  if command -v gh >/dev/null 2>&1 && gh release download "$tag" -R "$repo" -p "*.zip" -D "$(dirname "$dest")" --clobber; then
    return 0
  fi
  # Fallback (gh missing or not logged in): public REST asset download.
  echo "gh download unavailable/failed - falling back to curl/REST for $repo@$tag"
  local aid
  aid="$(curl -fsSL "https://api.github.com/repos/$repo/releases/tags/$tag" \
    | python3 -c 'import sys,json; print(json.load(sys.stdin)["assets"][0]["id"])')"
  curl -fsSL -H "Accept: application/octet-stream" \
    -o "$dest" "https://api.github.com/repos/$repo/releases/assets/$aid"
}

: > "$RESULTS"
for spec in "${SPECS[@]}"; do
  IFS='|' read -r sym repo tag sign <<< "$spec"
  if [ -n "${SYMBOLS:-}" ] && [[ " $SYMBOLS " != *" $sym "* ]]; then continue; fi
  symdir="$DL_DIR/$sym"; mkdir -p "$symdir"
  zip="$symdir/${sym}_ticks_2026.zip"
  echo "=== $sym ($repo, expected sign $sign) ==="
  if [ "${SKIP_DOWNLOAD:-0}" != "1" ] && ! find "$symdir" -maxdepth 1 -name '*.zip' | grep -q . \
     && ! find "$symdir" -name '*.csv' | grep -q .; then
    download_zip "$repo" "$tag" "$zip" || { echo "DOWNLOAD FAILED for $sym" | tee -a "$RESULTS"; continue; }
  fi
  if [ "${DRY_RUN:-0}" != "1" ]; then
    found_zip="$(find "$symdir" -maxdepth 1 -name '*.zip' | head -1)"
    if [ -n "$found_zip" ] && ! find "$symdir" -name '*.csv' | grep -q .; then
      command -v unzip >/dev/null 2>&1 && unzip -o -q "$found_zip" -d "$symdir" || python3 -m zipfile -e "$found_zip" "$symdir"
    fi
    csv="$(find "$symdir" -name '*.csv' -type f | head -1)"
    if [ -z "$csv" ]; then echo "NO CSV found for $sym in $symdir" | tee -a "$RESULTS"; continue; fi
    echo "CSV: $csv"
    # --- clock alignment scan: find feed time shift vs gold, then apply it ---
    align_out="$(python3 scripts/cross_symbol_tick_candidates_check.py \
      --gold-dir "$GOLD_DIR" --from 2026-08-01 --to 2026-08-31 \
      --candidate-csv "$csv" --expected-sign "$sign" --label "$sym" \
      --alignment-scan 2>&1)"
    echo "$align_out" | tee -a "$RESULTS"
    offset="$(printf '%s\n' "$align_out" | grep -m1 -- '-> --clock-offset-seconds' \
      | sed -E 's/.*--clock-offset-seconds ([+-][0-9]+).*/\1/')"
    case "$offset" in
      ''|*[!0-9+-]*) offset=0 ;;
    esac
    echo "Applied clock offset for $sym: $offset seconds" | tee -a "$RESULTS"
    python3 scripts/cross_symbol_tick_candidates_check.py \
      --gold-dir "$GOLD_DIR" --from 2026-08-01 --to 2026-08-31 \
      --candidate-csv "$csv" --expected-sign "$sign" --label "$sym" \
      --clock-offset-seconds "$offset" \
      --json "$DL_DIR/${sym}_2026-08.json" 2>&1 | tee -a "$RESULTS"
  fi
done

echo
echo "Done. Results saved to: $RESULTS"
echo "Send that file (or its contents) back for analysis."
