#!/usr/bin/env bash
# Run the 6-month V5 replay + the monthly/hourly report from this folder.
# Put the MT5 exports here first:
#   data/<SYMBOL>_m1_6m.csv
#   data/<SYMBOL>_m1_6m.spec.json
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p data out

shopt -s nullglob
csvs=()
for f in data/*_m1_6m.csv data/*_m1_6m.csv.gz; do
  size=$(stat -c%s "$f")
  if [ "$size" -lt 5000 ]; then
    echo "[SKIP] $f is only ${size} bytes (header only / no history)" >&2
    continue
  fi
  spec="${f%.gz}"
  spec="${spec%.csv}.spec.json"
  if [ ! -f "$spec" ]; then
    echo "[ERROR] missing $spec" >&2
    exit 2
  fi
  csvs+=("$f")
done

if [ ${#csvs[@]} -eq 0 ]; then
  echo "[ERROR] no usable data/*_m1_6m.csv found." >&2
  echo "        copy the Alpari exports into $(pwd)/data/ and run again." >&2
  exit 2
fi

args=()
for f in "${csvs[@]}"; do args+=(--csv "$f"); done

echo "[INFO] replaying ${#csvs[@]} file(s): ${csvs[*]}"
PYTHONPATH=src python3 scripts/backtest_v5_csv.py "${args[@]}" \
  --model v5_m5_pullback --hours-tz Asia/Tehran --progress-every 25000 \
  --out out/v5_6m.json \
  --svg out/hourly.svg \
  --monthly-csv out/monthly.csv

PYTHONPATH=src python3 scripts/analyze_v5_json.py \
  --json out/v5_6m.json \
  --md out/report_6m.md \
  --svg-dir out/svg \
  --hours-tz Asia/Tehran

echo
echo "[DONE]"
echo "  report : $(pwd)/out/report_6m.md"
echo "  charts : $(pwd)/out/svg/"
echo "  data   : $(pwd)/out/v5_6m.json / out/monthly_*.csv"
