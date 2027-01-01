import fs from "node:fs";
import { getMonths } from "/tmp/rt/x/v4b/src/lib/engine/data.ts";
const mean = (a:number[])=>a.reduce((s,x)=>s+x,0)/a.length;
const ms = getMonths(20260214);
const all: any[] = ms.flatMap(m=>m.candles);
const sp = all.map(c=>c.spread).sort((a,b)=>a-b);
const rg = all.map(c=>c.high-c.low).sort((a,b)=>a-b);
const px = all.map(c=>c.close);
console.log("SYNTHETIC", JSON.stringify({n:all.length, days:ms.reduce((s:number,m:any)=>s+m.days,0), spread_mean:+mean(sp).toFixed(3), spread_median:+sp[sp.length>>1].toFixed(3), spread_min:+sp[0].toFixed(3), spread_max:+sp[sp.length-1].toFixed(3), range_mean:+mean(rg).toFixed(3), range_median:+rg[rg.length>>1].toFixed(3), price_min:Math.min(...px), price_max:Math.max(...px)}));
const REAL = ["khordad","tir","mordad","shahrivar","mehr","aban","azar"];
const rs:number[]=[], rr:number[]=[], rp:number[]=[];
for (const m of REAL){ const cs=JSON.parse(fs.readFileSync(`/tmp/rt/m1real/${m}.json`,"utf8")).candles; for(const c of cs){rs.push(c.spread);rr.push(c.high-c.low);rp.push(c.close);} }
rs.sort((a,b)=>a-b); rr.sort((a,b)=>a-b);
console.log("REAL", JSON.stringify({n:rs.length, spread_mean:+mean(rs).toFixed(3), spread_median:+rs[rs.length>>1].toFixed(3), spread_min:+rs[0].toFixed(3), spread_max:+rs[rs.length-1].toFixed(3), range_mean:+mean(rr).toFixed(3), range_median:+rr[rr.length>>1].toFixed(3), price_min:Math.min(...rp), price_max:Math.max(...rp)}));
