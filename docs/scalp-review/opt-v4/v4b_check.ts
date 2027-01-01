import fs from "node:fs";
import { runMonth, DEFAULT_PARAMS } from "/tmp/rt/x/v4b/src/lib/engine/strategy.ts";
const MONTHS = ["khordad","tir","mordad","shahrivar","mehr","aban","azar"];
function mk(over:any, cap?:number, sessionOnly?:boolean) {
  let net=0, minPnl=1e9, legs=0, per:any={};
  MONTHS.forEach((m,k)=>{
    let cs = JSON.parse(fs.readFileSync(`/tmp/rt/m1real/${m}.json`,"utf8")).candles;
    // recompute dayIndex by real gap
    let day=-1, prev=-1e18; for(const c of cs){ if(c.t-prev>4*3600) day++; prev=c.t; c.dayIndex=k*50+day; c.monthIdx=k; }
    if (sessionOnly) { // keep only 08:00-15:00 UTC minutes (like the engine assumes)
      cs = cs.map((c:any)=>{ const d=new Date(c.t).getUTCHours(); return {...c, _h:d}; });
      const keep = cs.filter((c:any)=> c._h>=8 && c._h<15);
      let d2=-1, p2=-1e18; for(const c of keep){ if(c.t-p2>4*3600) d2++; p2=c.t; c.dayIndex=k*50+d2; c.monthIdx=k; }
      cs = keep;
    }
    const r = runMonth(cs, { ...DEFAULT_PARAMS, ...over } as any);
    const n = r.closed.reduce((s:number,x:any)=>s+x.pnl,0); net+=n; legs+=r.closed.length; per[m]=Math.round(n);
    for (const x of r.closed) if (x.pnl<minPnl) minPnl=x.pnl;
  });
  return {net:Math.round(net), legs, minPnl:+minPnl.toFixed(2), per};
}
console.log("all 24h, defaults cap off, flat 0.01, no comm:", JSON.stringify(mk({entry_spread_cap:0, lot_mode:"flat", flat_lot:0.01, commission_per_lot:0, quality_lot:0, quality_min_score:-9, leg_sl_atr:0},0)));
console.log("session 08-15 only, same:", JSON.stringify(mk({entry_spread_cap:0, lot_mode:"flat", flat_lot:0.01, commission_per_lot:0, quality_lot:0, quality_min_score:-9, leg_sl_atr:0},0,true)));
