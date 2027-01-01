import fs from "node:fs";
import { runMonth, DEFAULT_PARAMS } from "/tmp/rt/x/v4b/src/lib/engine/strategy.ts";
const MONTHS = ["khordad","tir","mordad","shahrivar","mehr","aban","azar"];
const DATA: Record<string, any[]> = {};
for (const m of MONTHS) {
  const cs = JSON.parse(fs.readFileSync(`/tmp/rt/m1real/${m}.json`, "utf8")).candles;
  let day = -1, prev = -1e18;
  for (const c of cs) { if (c.t - prev > 4 * 3600) day++; prev = c.t; c.dayIndex = day; c.monthIdx = MONTHS.indexOf(m); }
  DATA[m] = cs;
}
function ev(over: any) {
  let net = 0, is = 0, oos = 0, legs = 0; let gp = 0, gl = 0;
  const monthly: any = {};
  MONTHS.forEach((m, k) => {
    const r = runMonth(DATA[m], { ...DEFAULT_PARAMS, ...over } as any);
    const n = r.closed.reduce((s: number, x: any) => s + x.pnl, 0);
    net += n; if (k < 4) is += n; else oos += n; legs += r.closed.length;
    for (const x of r.closed) { if (x.pnl > 0) gp += x.pnl; else gl -= x.pnl; }
    monthly[m] = Math.round(n);
  });
  return { net: Math.round(net), is: Math.round(is), oos: Math.round(oos), legs, pf: gl ? +(gp/gl).toFixed(3) : 0, monthly };
}
const grid: any[] = [];
for (const cap of [0.6, 0.8, 1.2]) for (const arm of [1.0, 1.5, 2.0]) for (const tp of [1.5, 2.4, 4.0]) for (const bsl of [1.6, 2.5, 4.0]) {
  grid.push({ entry_spread_cap: cap, arm_atr: arm, tp_atr: tp, basket_sl_atr: bsl, lot_mode: "flat", flat_lot: 0.01, commission_per_lot: 0, quality_lot: 0, leg_sl_atr: 0, quality_min_score: -9 });
}
let best: any = null;
for (const g of grid) { const r = ev(g); if (!best || r.net > best.r.net) best = { g, r }; }
console.log("grid size", grid.length, "best:", JSON.stringify(best));
// second sweep around best, with ladder 0.06 like the doc claim
const bestG = { ...best.g };
for (const ladder of [false, true]) for (const q of [0, 1]) {
  const over = { ...bestG, lot_mode: ladder ? "ladder" : "flat", ladder_start: 0.06, lot_max: 0.09, quality_lot: q, quality_min_score: q ? 0.5 : -9, leg_sl_atr: q ? 1.6 : 0 };
  console.log(JSON.stringify({ ladder, q }), JSON.stringify(ev(over)));
}
// check the doc's own default config on real data, only changing spread cap and lot mode
for (const cap of [0, 0.5, 0.8, 5]) {
  console.log("defaults cap="+cap, JSON.stringify(ev({ entry_spread_cap: cap, commission_per_lot: 0 })));
}
