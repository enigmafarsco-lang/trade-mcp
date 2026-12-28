#!/usr/bin/env bash
# Replay the user's episode model (trend -> pullback -> BOS) on the candidate
# tick CSVs already downloaded under ~/candidate_ticks_2026 (Aug 2026 window).
# Points are 1s-aggregated ticks (same convention as the gold cache tests).
# Alignment was verified in the 2026-08 rerun: all six Dukascopy feeds are
# already UTC-aligned with gold (offset 0), so no clock correction is applied.
#
# Usage (from repo root):
#   bash scripts/run_bos_replay_candidates.sh
#   SKIP_DOWNLOAD-style rerun is implicit: it only reads existing CSVs.
#   SYMBOLS="EURUSD GBPUSD" bash scripts/run_bos_replay_candidates.sh
#   DRY_RUN=1 bash scripts/run_bos_replay_candidates.sh
set -u

DL_DIR="${DL_DIR:-$HOME/candidate_ticks_2026}"
RESULTS="$DL_DIR/results_bos_2026-08.txt"
SYMS=(EURUSD GBPUSD USDJPY AUDUSD USDCAD USDCHF)

run_one() {
  local sym="$1" leg="$2" extra="$3" csv="$4"
  echo "--- $sym leg>=$leg $extra ---"
  if [ "${DRY_RUN:-0}" = "1" ]; then
    echo "DRY: python3 scripts/trend_pullback_bos_replay.py --candidate-csv $csv --from 2026-08-01 --to 2026-08-31 --n-list 2500 --ga-list 1000 --min-leg-bp $leg $extra"
    return
  fi
  # shellcheck disable=SC2086
  python3 scripts/trend_pullback_bos_replay.py \
    --candidate-csv "$csv" --from 2026-08-01 --to 2026-08-31 \
    --n-list 2500 --ga-list 1000 --min-leg-bp "$leg" $extra 2>&1 | tee -a "$RESULTS"
}

: > "$RESULTS"
for sym in "${SYMS[@]}"; do
  if [ -n "${SYMBOLS:-}" ]; then
    case " $SYMBOLS " in *" $sym "*) ;; *) continue ;; esac
  fi
  csv="$(find "$DL_DIR/$sym" -name '*.csv' -type f 2>/dev/null | head -1)"
  echo "=== $sym (csv: ${csv:-NOT FOUND}) ===" | tee -a "$RESULTS"
  if [ -z "$csv" ]; then continue; fi
  run_one "$sym" 15 "" "$csv"
  run_one "$sym" 15 "--adx-min 25 --disp3-min-bp 10" "$csv"
  run_one "$sym" 30 "" "$csv"
done

echo
echo "Done. Results saved to: $RESULTS"
