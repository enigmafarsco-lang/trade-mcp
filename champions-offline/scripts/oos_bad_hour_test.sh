#!/usr/bin/env bash
# Out-of-sample test of the bad-hour rule (mother rule and basket rule) for BITCOIN_i and ETHEREUM_i.
#
# For each capital:
#   1. IN-SAMPLE: full history, one replay (saved to $OUT/trades_*.json, reused by the next runs).
#   2. FOLD A: layout + bad hours learned on data BEFORE $SPLIT, tested on data FROM $SPLIT.
#   3. FOLD B: layout + bad hours learned on data FROM $SPLIT, tested on data BEFORE $SPLIT.
# Then prints $OUT/SUMMARY.txt.
#
# Usage (repo root):  bash champions-offline/scripts/oos_bad_hour_test.sh
# Override with env vars when needed, e.g. SYMS="XAUUSD_i" CAPS=1000 bash ...
set -euo pipefail
cd "$(dirname "$0")/../.."

FILES="${FILES:-/media/joshua/Linux/Trade/MT5/prefix/drive_c/Program Files/MetaTrader 5/MQL5/Files}"
SYMS="${SYMS:-BITCOIN_i ETHEREUM_i}"
CAPS="${CAPS:-1000 2410.66}"
DATA_START="${DATA_START:-2025-11-01}"
SPLIT="${SPLIT:-2026-07-01}"
SUFFIX="${SUFFIX:-_m1_2025_2026_fresh.csv}"
OUT="${OUT:-$HOME/oos_bad_hour}"
mkdir -p "$OUT"
S=(python3 champions-offline/scripts/child_ten_filter_stats.py)

for CAP in $CAPS; do
  for SYM in $SYMS; do
    CSV="${CSV_FILE:-$FILES/${SYM}${SUFFIX}}"
    if [ ! -f "$CSV" ]; then echo "MISSING CSV: $CSV" >&2; exit 1; fi
    TF="$OUT/trades_${SYM}_cap${CAP}.json"
    COMMON=(--mt5-csv "$CSV" --symbol "$SYM" --variants baseline --no-cache --capital "$CAP" --trades-file "$TF")
    echo "== $SYM capital=$CAP : in-sample"
    "${S[@]}" "${COMMON[@]}" --out "$OUT/is_${SYM}_${CAP}.json" > "$OUT/is_${SYM}_${CAP}.txt" 2>&1
    echo "== $SYM capital=$CAP : fold A (learn < $SPLIT, test >= $SPLIT)"
    "${S[@]}" "${COMMON[@]}" --start "$SPLIT" --learn-end "$SPLIT" \
      --out "$OUT/foldA_${SYM}_${CAP}.json" > "$OUT/foldA_${SYM}_${CAP}.txt" 2>&1
    echo "== $SYM capital=$CAP : fold B (learn >= $SPLIT, test $DATA_START .. $SPLIT)"
    "${S[@]}" "${COMMON[@]}" --start "$DATA_START" --end "$SPLIT" --learn-start "$SPLIT" \
      --out "$OUT/foldB_${SYM}_${CAP}.json" > "$OUT/foldB_${SYM}_${CAP}.txt" 2>&1
  done
done

python3 - "$OUT" "$CAPS" "$SYMS" "$SPLIT" > "$OUT/SUMMARY.txt" <<'PYEOF'
import json, os, sys

out, caps, syms, split = sys.argv[1], sys.argv[2].split(), sys.argv[3].split(), sys.argv[4]
PASS_NOTE = ("RULE (decided before looking at the numbers): a filter is KEPT only if, in BOTH folds, "
             "its basket net is higher than no_filter AND its max drawdown is not higher.")
L = [PASS_NOTE, "NOTE: basket = mother + ten children; PF = gross profit / |gross loss|; "
     "maxDD = peak-to-trough drop of cumulative basket net in open-time order (approximation); "
     "delta = basket net minus no_filter in the same fold."]
for cap in caps:
    for sym in syms:
        L.append("")
        L.append(f"##### {sym}   capital = {cap} #####")
        res = {}
        for tag, label in [("is", "IN-SAMPLE (full history)"),
                           ("foldA", f"FOLD A: learn before {split}, test from {split}"),
                           ("foldB", f"FOLD B: learn from {split}, test before {split}")]:
            p = os.path.join(out, f"{tag}_{sym}_{cap}.json")
            if not os.path.exists(p):
                L.append(f"  {label}: MISSING {p}")
                continue
            d = json.load(open(p, encoding="utf-8"))
            v = d["variants"]["baseline"]
            rows = {r["row"]: r for r in v["rows"]}
            res[tag] = rows
            L.append(f"  {label}")
            L.append("    arrangement: " + ", ".join(f"c{x['candle']}:{x['mult']:.0f}x" for x in v["children_arrangement"]))
            L.append(f"    bad hours, mother rule : London {v['bad_buckets']['London']} | NewYork {v['bad_buckets']['NewYork']}")
            L.append(f"    bad hours, basket rule : London {v['bad_buckets_basket']['London']} | NewYork {v['bad_buckets_basket']['NewYork']}")
            L.append(f"    {'row':<20} {'mothers':>7} {'basketNet$':>11} {'PF':>6} {'win%':>6} {'maxDD$':>9} {'delta$':>10}")
            for name in ["no_filter", "bad_hour_only", "bad_hour_basket", "chain3_only", "bad_plus_chain3"]:
                r = rows.get(name)
                if not r:
                    continue
                pf = r["basket_pf"] if r["basket_pf"] is not None else 0.0
                L.append(f"    {name:<20} {r['kept_mothers']:>7} {r['basket']:>+11.2f} {pf:>6.2f} "
                         f"{r['basket_win_pct']:>5.1f}% {r['basket_max_dd']:>9.2f} {r['delta_vs_no_filter']:>+10.2f}")
            L.append("")
        for tag in ("foldA", "foldB"):
            if tag not in res:
                continue
            base = res[tag]["no_filter"]
            for name in ("bad_hour_only", "bad_hour_basket"):
                r = res[tag].get(name)
                if not r:
                    continue
                net_ok = r["basket"] > base["basket"]
                dd_ok = r["basket_max_dd"] <= base["basket_max_dd"]
                enough = r["kept_mothers"] >= 30
                ok = net_ok and dd_ok
                L.append(f"  VERDICT {tag} {name}: net {'UP' if net_ok else 'DOWN'} ({r['delta_vs_no_filter']:+.2f}), "
                         f"maxDD {'OK' if dd_ok else 'WORSE'} ({r['basket_max_dd']:.2f} vs {base['basket_max_dd']:.2f}), "
                         f"mothers {r['kept_mothers']}{'' if enough else ' (LOW SAMPLE <30)'} -> {'PASS' if ok else 'FAIL'}")
        for name in ("bad_hour_only", "bad_hour_basket"):
            both = all(res.get(t, {}).get(name) and res[t][name]["basket"] > res[t]["no_filter"]["basket"]
                       and res[t][name]["basket_max_dd"] <= res[t]["no_filter"]["basket_max_dd"]
                       and res[t][name]["kept_mothers"] >= 30
                       for t in ("foldA", "foldB") if t in res)
            n_folds = sum(1 for t in ("foldA", "foldB") if t in res)
            L.append(f"  FINAL {sym} {cap} {name}: {'KEEP' if both and n_folds == 2 else 'DROP'} "
                     f"(folds found: {n_folds}; KEEP needs PASS and >=30 mothers in both folds)")
print("\n".join(L))
PYEOF

echo
cat "$OUT/SUMMARY.txt"
echo
echo "Files in $OUT"
