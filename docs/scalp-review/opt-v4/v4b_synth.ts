import { getMonths } from "/tmp/rt/x/v4b/src/lib/engine/data.ts";
import { evaluateCandidate } from "/tmp/rt/x/v4b/src/lib/engine/metrics.ts";
import { DEFAULT_PARAMS, runMonth } from "/tmp/rt/x/v4b/src/lib/engine/strategy.ts";
import fs from "node:fs";
const months = getMonths(20260214);
let total=0;
const per:any={};
for (const m of months) { const r = runMonth(m.candles, DEFAULT_PARAMS); const n = r.closed.reduce((s,x)=>s+x.pnl,0); per[m.nameFa]=Math.round(n); total+=n; }
console.log("synthetic (zip data, seed 20260214) 7mo net:", Math.round(total), JSON.stringify(per));
const ev = evaluateCandidate(months, DEFAULT_PARAMS);
console.log("evaluateCandidate:", JSON.stringify({is:+ev.isNet.toFixed(0), oos:+ev.oosNet.toFixed(0), net:+ev.totalNet.toFixed(0), mdd:+ev.mdd.toFixed(0), pf:+ev.profitFactor.toFixed(2), openEnd:ev.openEnd, verdict:ev.verdict}));
fs.writeFileSync("/tmp/rt/synth7.json", JSON.stringify({per, is:ev.isNet, oos:ev.oosNet, net:ev.totalNet, mdd:ev.mdd, pf:ev.profitFactor, verdict:ev.verdict}));
// dump synthetic candles to json for python port
const dump:any={};
for (const m of months) dump[m.key] = {nameFa:m.nameFa, days:m.days, candles:m.candles};
fs.writeFileSync("/tmp/rt/synth7_candles.json", JSON.stringify(dump));
console.log("keys", months.map(m=>m.key).join(","), "days", months.map(m=>m.days).join(","), "n", months.map(m=>m.candles.length).join(","));
