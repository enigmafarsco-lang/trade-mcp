import fs from "node:fs";
import { runMonth, DEFAULT_PARAMS } from "/tmp/rt/x/v4b/src/lib/engine/strategy.ts";
const MONTHS = ["khordad","tir","mordad","shahrivar","mehr","aban","azar"];
const DATA: Record<string, any[]> = {};
for (const m of MONTHS) DATA[m] = JSON.parse(fs.readFileSync(`/tmp/rt/m1real/${m}.json`, "utf8")).candles;
// give each candle a fake dayIndex & monthIdx (session 24h -> day bucket)
for (const m of MONTHS) {
  const cs = DATA[m]; let day = -1, prev = -1e18;
  for (const c of cs) { if (c.t - prev > 4 * 3600) day++; prev = c.t; c.dayIndex = day; c.monthIdx = MONTHS.indexOf(m); }
}
const mode = process.argv[2] || "default";
function P(over: any) { return { ...DEFAULT_PARAMS, ...over } as any; }
function runAll(over: any) {
  const per: any = {}; let net = 0, isNet = 0, oosNet = 0, legs = 0, days = 0; const monthly: any = {};
  MONTHS.forEach((m, k) => {
    const r = runMonth(DATA[m], P(over));
    const closed = r.closed; const n = closed.reduce((s, x) => s + x.pnl, 0);
    per[m] = { net: Math.round(n), closed: closed.length, opened: r.legsOpened ?? closed.length };
    net += n; monthly[m] = Math.round(n); if (k < 4) isNet += n; else oosNet += n; legs += closed.length;
  });
  return { net: Math.round(net), is: Math.round(isNet), oos: Math.round(oosNet), legs, monthly };
}
const sets: [string, any][] = [
  ["v4b defaults (as shipped)", {}],
  ["spread cap off", { entry_spread_cap: 0 }],
  ["spread cap 0.8", { entry_spread_cap: 0.8 }],
];
for (const [name, ov] of sets) {
  if (mode === "only" && name !== process.argv[3]) continue;
  const t0 = Date.now();
  const r = runAll(ov);
  console.log(name.padEnd(28), JSON.stringify(r), `${((Date.now()-t0)/1000).toFixed(1)}s`);
}
