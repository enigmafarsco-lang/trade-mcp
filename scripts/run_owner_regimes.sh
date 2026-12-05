#!/usr/bin/env bash
# Run from the owner's Git checkout, NOT the installed Studio. No pip, MT5 or services.
# See docs/OFFLINE-OWNER-REGIMES-FA.md. This recipe is specifically for the three owner file-days.
set -euo pipefail
umask 077
repo=$(git rev-parse --show-toplevel)
rev=$(git -C "$repo" rev-parse --verify "${RESEARCH_REV:-FETCH_HEAD}^{commit}")
day=${OWNER_DAY:-2026-12-02}
cut=${BEFORE_UTC:-17:14:08}
prior=${PREVIOUS_DAYS:-2}
logs=${OWNER_LOGS_DIR:-"$HOME/trade-mcp-live/logs"}
if [[ ! -d "$logs" ]]; then printf 'Missing owner logs: %s\n' "$logs" >&2; exit 2; fi
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
mkdir "$work/input"
git -C "$repo" archive "$rev" src/trade_mcp scripts/offline_m1_basket_audit.py \
    scripts/offline_m5_turn_ladder.py scripts/offline_owner_regimes.py | tar -xf - -C "$work"
printf 'Offline code %s; single input root: %s\n' "$rev" "$logs" >&2
# Freeze only mapped symbol/day tapes and the two optional close journals; never any order,
# state, .env, backup, timestamped capture or other root. Pin ALL byte lengths before copying.
python3 -I -S -B - "$work" "$logs" "$day" "$prior" <<'PY'
import os
import sys
from datetime import date, timedelta
from pathlib import Path
work, root = map(Path, sys.argv[1:3])
day, prior = date.fromisoformat(sys.argv[3]), int(sys.argv[4])
if not 0 <= prior <= 14: sys.exit("PREVIOUS_DAYS must be in 0..14")
dates = [(day-timedelta(days=k)).strftime("%Y%m%d") for k in range(prior+1)]
sys.path.insert(0, str(work / 'scripts'))
import offline_m1_basket_audit as audit
names = [f"s1_ticks_{s.replace(' ', '_')}_{d}.jsonl" for s in audit.DEFAULT_ALPARI_SPECS
         for d in dates]
files = [(p,p.stat()) for name in [*names,*audit.JOURNALS] if (p:=root/name).is_file()]
for p,st in files:
    with p.open('rb') as src, (work/'input'/p.name).open('xb') as dst:
        if not os.path.samestat(st,os.fstat(src.fileno())):
            sys.exit(f'Input rotated: {p.name}; use a stable copy')
        left=st.st_size
        while left:
            data=src.read(min(left,1024*1024))
            if not data: sys.exit(f'Input truncated: {p.name}; use a stable copy')
            dst.write(data)
            left-=len(data)
        end=p.stat()
        if (not os.path.samestat(st,end) or end.st_size<st.st_size or
            (end.st_size==st.st_size and end.st_mtime_ns!=st.st_mtime_ns)):
            sys.exit(f'Input changed: {p.name}; use a stable copy')
    (work/'input'/p.name).chmod(0o400)
print(f'Frozen byte prefixes: {len(files)} files, {sum(st.st_size for _,st in files)} bytes.',file=sys.stderr)
PY
args=(--logs-dir "$work/input" --day "$day" --before-utc "$cut" --previous-days "$prior"
      --legacy-prefix --owner-regimes --json --fee-per-lot "${FEE_PER_LOT:-0}")
if [[ -n "${MAX_TOTAL_LOT:-}" ]]; then args+=(--max-total-lot "$MAX_TOTAL_LOT"); fi
if [[ -n "${RESEARCH_SPECS:-}" ]]; then args+=(--specs "$RESEARCH_SPECS"); fi
# Keep a portable, private *summary*, even if coverage was insufficient (exit 2).
status=0
python3 -I -S -B "$work/scripts/offline_m5_turn_ladder.py" "${args[@]}" >"$work/result.json" || status=$?
if [[ -s "$work/result.json" ]]; then
    out=$(mktemp -d "${TMPDIR:-/tmp}/owner-study.XXXXXXXX")
    report="$out/owner-regimes-${day}-${rev:0:12}.json.gz"
    gzip -c <"$work/result.json" >"$report"
    python3 -I -S -B - "$work" >"$out/comparisons.tsv" <<'PY'
import json
import sys
from pathlib import Path
work=Path(sys.argv[1]);sys.path.insert(0,str(work/'scripts'))
from offline_owner_regimes import comparison_table
with (work/'result.json').open() as f:
    comparison_table(json.load(f),sys.stdout)
PY
    printf 'TABLE=%s\nREPORT=%s\n' "$out/comparisons.tsv" "$report"
fi
exit "$status"
