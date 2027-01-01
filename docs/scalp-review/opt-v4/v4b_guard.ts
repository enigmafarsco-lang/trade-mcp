import fs from "node:fs";
import { evaluateCandidate } from "/tmp/rt/x/v4b/src/lib/engine/metrics.ts";
import { DEFAULT_PARAMS } from "/tmp/rt/x/v4b/src/lib/engine/strategy.ts";
const MONTHS = ["khordad","tir","mordad","shahrivar","mehr","aban","azar"];
const NAMES = ["خرداد","تیر","مرداد","شهریور","مهر","آبان","آذر"];
const months: any[] = [];
MONTHS.forEach((m, k) => {
  const cs = JSON.parse(fs.readFileSync(`/tmp/rt/m1real/${m}.json`, "utf8")).candles;
  let day = -1, prev = -1e18, lastDay = -1;
  for (const c of cs) { if (c.t - prev > 4 * 3600) day++; prev = c.t; c.dayIndex = k * 40 + day; c.monthIdx = k; lastDay = day; }
  months.push({ key: m, nameFa: NAMES[k], candles: cs, days: lastDay + 1 });
});
for (const [name, over] of [["zip defaults (spread cap 0.28, ladder+quality)", {}], ["spread cap 0.6, flat 0.01, no quality/leg_sl", { entry_spread_cap: 0.6, lot_mode: "flat", flat_lot: 0.01, commission_per_lot: 0, quality_lot: 0, quality_min_score: -9, leg_sl_atr: 0 }]] as [string, any][]) {
  const ev = evaluateCandidate(months, { ...DEFAULT_PARAMS, ...over } as any);
  console.log("=== " + name);
  console.log("  verdict:", ev.verdict, "net", Math.round(ev.totalNet), "is", Math.round(ev.isNet), "oos", Math.round(ev.oosNet), "mdd", Math.round(ev.mdd), "pf", +ev.profitFactor.toFixed(3), "openEnd", ev.openEnd);
  for (const g of ev.guardrails) console.log("   ", g.pass ? "PASS" : "FAIL", "|", g.label, "|", g.detail);
  console.log("  monthly:", ev.months.map((m: any) => `${m.nameFa}:${Math.round(m.net)}(${m.legsClosed}legs,${m.days}d)`).join("  "));
}
