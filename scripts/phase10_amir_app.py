#!/usr/bin/env python3
"""
Phase 10 Live Replay App: Amir Raw (BASE) vs GS-Confirmed (CONFIRM)
Optimal converged defaults: ma1=850, lb1=200, avg_n=16, sum=1000, thr=1075.0, ma2=300, lb2=8, max_wait=10000.
Works with both /tmp/*.pkl and --ticks-dir / --symbol XAUUSD_i.
"""
from __future__ import annotations

import argparse
import bisect
import csv
import json
import os
import pickle
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, List, Tuple
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import phase10_amir_gs_master as p10  # noqa: E402

MONTH_DEFS = [
    ("Sep", "2026.09.", -3 * 3600, Path("/tmp/sep_ticks.pkl")),
    ("Oct", "2026.10.", -3 * 3600, Path("/tmp/2026-10-ticks.pkl")),
    ("Nov", "2026.11.", -2 * 3600, Path("/tmp/2026-11-ticks.pkl")),
    ("Dec", "2026.12.", -2 * 3600, Path("/tmp/2026-12-ticks.pkl")),
]

STATE: Dict = {
    "bundle_bytes": b"{}",
    "ticks_by_month": {},
    "ts_by_month": {},
}


def load_ticks_for_month(
    key: str, prefix: str, pkl_path: Path, ticks_dir: str | None, symbol: str, max_ticks: int
):
    if pkl_path.exists():
        with pkl_path.open("rb") as f:
            ticks = pickle.load(f)
        print(f"[+] {key}: loaded {len(ticks):,} ticks from {pkl_path}")
        return ticks
    from trade_mcp.candle_replay import discover_local_tick_files, load_local_tick_files

    month_num = prefix.split(".")[1]
    year_num = prefix.split(".")[0]
    extra = [Path(ticks_dir)] if ticks_dir else None
    files = discover_local_tick_files(extra_dirs=extra, only_extra_dirs=bool(ticks_dir), symbol=symbol)
    matched = [
        p for p in files
        if f"{year_num}{month_num}" in p.name
        or f"{year_num}-{month_num}" in p.name
        or f"{year_num}_{month_num}" in p.name
    ]
    if matched:
        ticks, _ = load_local_tick_files(matched, max_ticks=max_ticks)
        print(f"[+] {key}: loaded {len(ticks):,} ticks from {len(matched)} auto-discovered files")
        return ticks
    print(f"[!] {key}: no tick files found")
    return []


def build_candles_15m(ticks, tf_sec: int = 900) -> List[List[float]]:
    candles = []
    cur_b = None
    o = h = l = c = 0.0
    for t in ticks:
        ts = float(t.ts)
        mid = (float(t.bid) + float(t.ask)) * 0.5
        b = int(ts // tf_sec) * tf_sec
        if cur_b is None:
            cur_b = b
            o = h = l = c = mid
        elif b != cur_b:
            candles.append([cur_b, round(o, 3), round(h, 3), round(l, 3), round(c, 3)])
            cur_b = b
            o = h = l = c = mid
        else:
            if mid > h:
                h = mid
            if mid < l:
                l = mid
            c = mid
    if cur_b is not None:
        candles.append([cur_b, round(o, 3), round(h, 3), round(l, 3), round(c, 3)])
    return candles


def summarize(rows: List[dict]) -> dict:
    n = len(rows)
    if n == 0:
        return {"n": 0, "wins": 0, "losses": 0, "wr": 0.0, "gp": 0.0, "gn": 0.0, "net": 0.0, "pf": 0.0, "avg": 0.0, "max_cl": 0.0}
    gp = sum(r["pnl"] for r in rows if r["pnl"] > 0)
    gn = sum(r["pnl"] for r in rows if r["pnl"] < 0)
    wins = sum(1 for r in rows if r["pnl"] > 0)
    net = gp + gn
    pf = (gp / abs(gn)) if gn < 0 else 99.0
    max_cl = min((r["pnl"] for r in rows), default=0.0)
    return {
        "n": n,
        "wins": wins,
        "losses": n - wins,
        "wr": round(wins / n * 100.0, 1),
        "gp": round(gp, 2),
        "gn": round(gn, 2),
        "net": round(net, 2),
        "pf": round(pf, 2),
        "avg": round(net / n, 2),
        "max_cl": round(max_cl, 2),
    }


def build_bundle(args: argparse.Namespace) -> None:
    amir_csv = Path(args.amir_csv)
    all_base: List[dict] = []
    all_conf: List[dict] = []
    monthly_stats: Dict[str, dict] = {}
    candles_15m: Dict[str, list] = {}

    for key, prefix, offset_sec, pkl_path in MONTH_DEFS:
        ticks = load_ticks_for_month(key, prefix, pkl_path, args.ticks_dir, args.symbol, args.max_ticks)
        if not ticks:
            monthly_stats[key] = {"base": summarize([]), "confirm": summarize([])}
            candles_15m[key] = []
            continue

        STATE["ticks_by_month"][key] = ticks
        ts_list = [float(t.ts) for t in ticks]
        STATE["ts_by_month"][key] = ts_list
        candles_15m[key] = build_candles_15m(ticks, 900)

        trades = p10._load_amir_trades(str(amir_csv), prefix, offset_sec)
        n = len(ticks)
        pref = [0.0] * (n + 1)
        for i, t in enumerate(ticks):
            pref[i + 1] = pref[i] + 0.5 * (float(t.bid) + float(t.ask))
        gs = p10._make_gs(pref, n, args.ma1_win, args.lb1, args.avg_n, args.sum_len)
        ma2 = p10._make_ma(pref, n, args.ma2_win)

        m_base = []
        m_conf = []
        for idx, tr in enumerate(trades):
            o_ts, c_ts, side_int, vol, profit = tr
            side = "BUY" if side_int == 1 else "SELL"
            i_open = bisect.bisect_left(ts_list, o_ts)
            if i_open >= n:
                continue
            i_close = bisect.bisect_left(ts_list, c_ts)
            if i_close >= n:
                i_close = n - 1
            o_px = float(ticks[i_open].ask) if side == "BUY" else float(ticks[i_open].bid)
            c_px = float(ticks[i_close].bid) if side == "BUY" else float(ticks[i_close].ask)
            rec_b = {
                "id": f"B-{key}-{idx+1}",
                "month": key,
                "direction": side,
                "volume": vol,
                "entry_ts": round(float(o_ts), 3),
                "exit_ts": round(float(c_ts), 3),
                "entry_price": round(float(o_px), 3),
                "exit_price": round(float(c_px), 3),
                "pnl": round(float(profit), 2),
                "confirmed": False,
            }
            m_base.append(rec_b)
            all_base.append(rec_b)

            # Exact Phase 10 GS State-Machine confirmation
            limit = min(n, i_open + args.max_wait)
            ok_idx = None
            for k in range(i_open, limit):
                if k < args.lb2:
                    continue
                g = gs[k]
                if g is None:
                    continue
                sl = ma2[k] - ma2[k - args.lb2]
                if side == "BUY":
                    if g >= args.thr and sl > 0:
                        ok_idx = k
                        break
                else:
                    if g <= -args.thr and sl < 0:
                        ok_idx = k
                        break
            if ok_idx is not None:
                t_en = ticks[ok_idx]
                ep_c = float(t_en.ask) if side == "BUY" else float(t_en.bid)
                rec_c = {
                    "id": f"C-{key}-{len(m_conf)+1}",
                    "month": key,
                    "direction": side,
                    "volume": vol,
                    "entry_ts": round(float(t_en.ts), 3),
                    "exit_ts": round(float(c_ts), 3),
                    "entry_price": round(ep_c, 3),
                    "exit_price": round(float(c_px), 3),
                    "pnl": round(float(profit), 2),
                    "confirmed": True,
                }
                m_conf.append(rec_c)
                all_conf.append(rec_c)

        monthly_stats[key] = {
            "base": summarize(m_base),
            "confirm": summarize(m_conf),
        }
        sb = monthly_stats[key]["base"]
        sc = monthly_stats[key]["confirm"]
        print(f"  [{key}] BASE: N={sb['n']} Net=${sb['net']:,.2f} PF={sb['pf']} WR={sb['wr']}% | CONFIRM: N={sc['n']} Net=${sc['net']:,.2f} PF={sc['pf']} WR={sc['wr']}%")

    bundle = {
        "meta": {
            "config": f"ma1={args.ma1_win} lb1={args.lb1} avg_n={args.avg_n} sum={args.sum_len} thr={args.thr} | MA{args.ma2_win}/lb{args.lb2} | max_wait={args.max_wait}",
        },
        "stats": {
            "monthly": monthly_stats,
            "total": {"base": summarize(all_base), "confirm": summarize(all_conf)},
        },
        "base_trades": all_base,
        "confirm_trades": all_conf,
        "candles_15m": candles_15m,
    }
    STATE["bundle_bytes"] = json.dumps(bundle).encode("utf-8")


HTML_PAGE = """<!DOCTYPE html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>فاز ۱۰ — موتور بهینه GS + خروج امیر (BASE vs CONFIRM)</title>
<style>
  :root {
    --bg:#0b1120; --panel:#111827; --border:#1f2937;
    --text:#e5e7eb; --muted:#9ca3af;
    --buy:#22c55e; --sell:#ef4444; --accent:#38bdf8; --amir:#f59e0b;
  }
  *{box-sizing:border-box}
  body{margin:0;font-family:Tahoma,system-ui,sans-serif;background:var(--bg);color:var(--text)}
  header{padding:14px 20px;border-bottom:1px solid var(--border);background:#0f172a;display:flex;flex-wrap:wrap;gap:12px;align-items:center;justify-content:space-between}
  h1{margin:0;font-size:17px;color:#f8fafc}
  .sub{font-size:12px;color:var(--muted);margin-top:3px}
  .controls{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
  .chk{display:inline-flex;align-items:center;gap:6px;background:#1e293b;border:1px solid #334155;padding:6px 12px;border-radius:8px;cursor:pointer;font-size:13px}
  .chk input{width:16px;height:16px;cursor:pointer}
  .btn{background:#1e293b;color:var(--text);border:1px solid #334155;padding:6px 12px;border-radius:8px;cursor:pointer;font-size:13px}
  .btn.active{background:var(--accent);color:#0b1120;border-color:var(--accent);font-weight:bold}
  main{padding:16px 20px;display:grid;gap:16px}
  .card{background:var(--panel);border:1px solid var(--border);border-radius:10px;padding:14px}
  .card h2{margin:0 0 10px 0;font-size:14px;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px}
  .stats-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(380px,1fr));gap:14px}
  table{width:100%;border-collapse:collapse;font-size:12px}
  th,td{padding:7px 8px;border-bottom:1px solid var(--border);text-align:center}
  th{background:#0f172a;color:#cbd5e1}
  .pos{color:var(--buy)} .neg{color:var(--sell)}
  .badge{display:inline-block;padding:2px 7px;border-radius:999px;font-size:11px;font-weight:bold}
  .b-buy{background:rgba(34,197,94,.15);color:var(--buy)}
  .b-sell{background:rgba(239,68,68,.15);color:var(--sell)}
  canvas{width:100%;height:340px;display:block;background:#090e1a;border:1px solid var(--border);border-radius:8px}
  .legend{display:flex;gap:14px;flex-wrap:wrap;font-size:12px;color:var(--muted)}
  .dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-left:4px;vertical-align:middle}
  .trade-list{max-height:280px;overflow-y:auto;border:1px solid var(--border);border-radius:8px}
  .trade-list tr{cursor:pointer}
  .trade-list tr:hover{background:#1e293b}
  .trade-list tr.selected{background:rgba(56,189,248,.18)}
  .kpi-row{display:flex;flex-wrap:wrap;gap:10px}
  .kpi{background:#0f172a;border:1px solid var(--border);border-radius:8px;padding:8px 12px;min-width:140px}
  .kpi .lbl{font-size:11px;color:var(--muted)}
  .kpi .val{font-size:15px;font-weight:bold;margin-top:2px}
</style>
</head>
<body>
<header>
  <div>
    <h1>فاز ۱۰: موتور تایید گرادیان (CONFIRM) در مقایسه با معاملات خام امیر (BASE)</h1>
    <div class="sub" id="cfg-line">پیش‌فرض بهینه بدون نیاز به تغییر تنظیمات | خروج از سیستم امیر (ReportHistory-amir.csv)</div>
  </div>
  <div class="controls">
    <button class="btn active" data-m="Sep">سپتامبر</button>
    <button class="btn" data-m="Oct">اکتبر</button>
    <button class="btn" data-m="Nov">نوامبر</button>
    <button class="btn" data-m="Dec">دسامبر</button>
    <label class="chk"><input type="checkbox" id="chk-conf" checked /><span>نمایش موتور ما (CONFIRM)</span></label>
    <label class="chk"><input type="checkbox" id="chk-base" checked /><span>نمایش معاملات امیر (BASE)</span></label>
  </div>
</header>
<main>
  <div class="kpi-row" id="kpis"></div>
  <div class="stats-grid">
    <div class="card"><h2>آمار موتور ما — CONFIRM (فیلتر GS=1075 + MA300/lb8 + خروج امیر)</h2><table id="tbl-conf"></table></div>
    <div class="card"><h2>آمار معاملات خام امیر — BASE (همهٔ معاملات ReportHistory-amir.csv)</h2><table id="tbl-base"></table></div>
  </div>
  <div class="card">
    <h2><span>چارت کندلی ۱۵ دقیقه‌ای (شروع و پایان هر معامله با خط متصل)</span>
      <span class="legend"><span><span class="dot" style="background:var(--buy)"></span>خرید (سبز)</span><span><span class="dot" style="background:var(--sell)"></span>فروش (قرمز)</span><span>خط ممتد = CONFIRM | خط‌چین = BASE امیر</span></span></h2>
    <canvas id="c-candle" width="1400" height="340"></canvas>
  </div>
  <div class="card">
    <h2><span id="tick-title">چارت تیک واقعی (برای زوم روی هر معامله کلیک کنید)</span>
      <span class="legend"><span>خط آبی = قیمت Mid تیک‌به‌تیک</span><span><span class="dot" style="background:var(--buy)"></span>خرید</span><span><span class="dot" style="background:var(--sell)"></span>فروش</span></span></h2>
    <canvas id="c-tick" width="1400" height="340"></canvas>
  </div>
  <div class="card">
    <h2><span>فهرست معاملات ماه انتخاب‌شده (کلیک = زوم روی هر دو چارت)</span>
      <span class="controls"><button class="btn active" id="tab-conf">موتور ما (CONFIRM)</button><button class="btn" id="tab-base">امیر خام (BASE)</button></span></h2>
    <div class="trade-list"><table id="tbl-trades"></table></div>
  </div>
</main>
<script>
let DATA=null, curMonth="Sep", listTab="conf", selectedTrade=null, curTicks=[];
const fmtM=v=>(v>=0?"+$":"-$")+Math.abs(v).toLocaleString("en-US",{minimumFractionDigits:2,maximumFractionDigits:2});
const fmtT=ts=>new Date(ts*1000).toISOString().slice(5,16).replace("T"," ");

async function init(){
  DATA=await (await fetch("/api/data")).json();
  document.getElementById("cfg-line").textContent="پیش‌فرض بهینه: "+DATA.meta.config+" | خروج از سیستم امیر";
  renderStats();
  selectFirst();
  drawCandle();
  await loadTicks();
}

function renderStats(){
  const tc=DATA.stats.total.confirm, tb=DATA.stats.total.base;
  document.getElementById("kpis").innerHTML=`
    <div class="kpi"><div class="lbl">CONFIRM کل (Sep–Dec)</div><div class="val pos">${fmtM(tc.net)}</div></div>
    <div class="kpi"><div class="lbl">PF / WR موتور ما</div><div class="val pos">PF ${tc.pf} | ${tc.wr}%</div></div>
    <div class="kpi"><div class="lbl">تعداد CONFIRM</div><div class="val">${tc.n} (${tc.wins}/${tc.losses})</div></div>
    <div class="kpi"><div class="lbl">BASE امیر کل</div><div class="val">${fmtM(tb.net)}</div></div>
    <div class="kpi"><div class="lbl">PF / WR امیر</div><div class="val">PF ${tb.pf} | ${tb.wr}%</div></div>
    <div class="kpi"><div class="lbl">تعداد BASE امیر</div><div class="val">${tb.n} (${tb.wins}/${tb.losses})</div></div>`;
  const mk=(key)=>{
    let h=`<tr><th>ماه</th><th>N</th><th>برد/باخت</th><th>WR</th><th>سود خالص</th><th>سود کل</th><th>زیان کل</th><th>PF</th><th>بیشترین ضرر</th></tr>`;
    for(const m of ["Sep","Oct","Nov","Dec"]){
      const s=DATA.stats.monthly[m][key];
      h+=`<tr><td>${m}</td><td>${s.n}</td><td>${s.wins}/${s.losses}</td><td>${s.wr}%</td>
        <td class="${s.net>=0?'pos':'neg'}">${fmtM(s.net)}</td><td class="pos">${fmtM(s.gp)}</td><td class="neg">${fmtM(s.gn)}</td><td>${s.pf}</td><td class="neg">${fmtM(s.max_cl)}</td></tr>`;
    }
    const t=DATA.stats.total[key];
    h+=`<tr style="font-weight:bold;background:#0f172a"><td>TOTAL</td><td>${t.n}</td><td>${t.wins}/${t.losses}</td><td>${t.wr}%</td>
      <td class="${t.net>=0?'pos':'neg'}">${fmtM(t.net)}</td><td class="pos">${fmtM(t.gp)}</td><td class="neg">${fmtM(t.gn)}</td><td>${t.pf}</td><td class="neg">${fmtM(t.max_cl)}</td></tr>`;
    return h;
  };
  document.getElementById("tbl-conf").innerHTML=mk("confirm");
  document.getElementById("tbl-base").innerHTML=mk("base");
}

function selectFirst(){
  const arr=(listTab==="conf"?DATA.confirm_trades:DATA.base_trades).filter(t=>t.month===curMonth);
  selectedTrade=arr[0]||null;
  renderList();
}

function renderList(){
  const arr=(listTab==="conf"?DATA.confirm_trades:DATA.base_trades).filter(t=>t.month===curMonth);
  let h=`<tr><th>شناسه</th><th>جهت</th><th>حجم</th><th>ورود</th><th>خروج</th><th>قیمت ورود</th><th>قیمت خروج</th><th>سود خالص</th></tr>`;
  const lim=Math.min(arr.length,400);
  for(let i=0;i<lim;i++){
    const t=arr[i];
    const sel=selectedTrade&&selectedTrade.id===t.id?"selected":"";
    const b=t.direction==="BUY"?`<span class="badge b-buy">BUY</span>`:`<span class="badge b-sell">SELL</span>`;
    h+=`<tr class="${sel}" data-i="${i}"><td>${t.id}</td><td>${b}</td><td>${t.volume}</td><td>${fmtT(t.entry_ts)}</td><td>${fmtT(t.exit_ts)}</td><td>${t.entry_price}</td><td>${t.exit_price}</td><td class="${t.pnl>=0?'pos':'neg'}">${fmtM(t.pnl)}</td></tr>`;
  }
  const el=document.getElementById("tbl-trades");
  el.innerHTML=h;
  el.querySelectorAll("tr[data-i]").forEach(tr=>tr.addEventListener("click",async()=>{
    selectedTrade=arr[Number(tr.dataset.i)];
    renderList(); drawCandle(); await loadTicks();
  }));
}

function drawCandle(){
  const cv=document.getElementById("c-candle"),ctx=cv.getContext("2d"),W=cv.width,H=cv.height;
  ctx.clearRect(0,0,W,H);
  const cs=DATA.candles_15m[curMonth]||[];
  if(!cs.length)return;
  const pL=58,pR=16,pT=16,pB=26,pw=W-pL-pR,ph=H-pT-pB;
  const minT=cs[0][0],maxT=cs[cs.length-1][0];
  let minP=Infinity,maxP=-Infinity;
  for(const c of cs){if(c[3]<minP)minP=c[3];if(c[2]>maxP)maxP=c[2];}
  const mg=(maxP-minP)*0.05||1;minP-=mg;maxP+=mg;
  const xO=t=>pL+((t-minT)/Math.max(1,maxT-minT))*pw;
  const yO=p=>pT+(1-(p-minP)/Math.max(0.01,maxP-minP))*ph;
  ctx.strokeStyle="#1e293b";ctx.fillStyle="#94a3b8";ctx.font="11px Tahoma";
  for(let i=0;i<=5;i++){const p=minP+(maxP-minP)*(i/5),y=yO(p);ctx.beginPath();ctx.moveTo(pL,y);ctx.lineTo(W-pR,y);ctx.stroke();ctx.fillText(p.toFixed(1),6,y+4);}
  const cw=Math.max(1,pw/cs.length*0.65);
  for(const c of cs){const x=xO(c[0]),yo=yO(c[1]),yh=yO(c[2]),yl=yO(c[3]),yc=yO(c[4]),up=c[4]>=c[1];
    ctx.strokeStyle=ctx.fillStyle=up?"#16a34a":"#dc2626";
    ctx.beginPath();ctx.moveTo(x,yh);ctx.lineTo(x,yl);ctx.stroke();
    ctx.fillRect(x-cw/2,Math.min(yo,yc),cw,Math.max(1,Math.abs(yc-yo)));}
  const drawT=(arr,dash)=>{
    ctx.save();if(dash)ctx.setLineDash([4,3]);
    for(const t of arr){
      const col=t.direction==="BUY"?"#22c55e":"#ef4444";
      const x1=xO(t.entry_ts),y1=yO(t.entry_price),x2=xO(t.exit_ts),y2=yO(t.exit_price);
      const sel=selectedTrade&&selectedTrade.id===t.id;
      ctx.strokeStyle=sel?"#38bdf8":col;ctx.lineWidth=sel?2.8:(dash?0.9:1.6);ctx.globalAlpha=sel?1:(dash?0.45:0.9);
      ctx.beginPath();ctx.moveTo(x1,y1);ctx.lineTo(x2,y2);ctx.stroke();
      const r=sel?5:(dash?2.2:3.2);ctx.fillStyle=col;
      ctx.beginPath();ctx.arc(x1,y1,r,0,Math.PI*2);ctx.fill();
      ctx.beginPath();ctx.arc(x2,y2,r,0,Math.PI*2);ctx.fill();
    }ctx.restore();
  };
  if(document.getElementById("chk-base").checked)drawT(DATA.base_trades.filter(t=>t.month===curMonth),true);
  if(document.getElementById("chk-conf").checked)drawT(DATA.confirm_trades.filter(t=>t.month===curMonth),false);
}

async function loadTicks(){
  if(!selectedTrade){curTicks=[];drawTick();return;}
  const dur=Math.max(120,selectedTrade.exit_ts-selectedTrade.entry_ts),pad=Math.max(90,dur*0.25);
  document.getElementById("tick-title").textContent=`چارت تیک واقعی — ${selectedTrade.id} (${selectedTrade.direction}, ${fmtM(selectedTrade.pnl)})`;
  const j=await (await fetch(`/api/ticks?month=${curMonth}&start=${selectedTrade.entry_ts-pad}&end=${selectedTrade.exit_ts+pad}`)).json();
  curTicks=j.ticks||[];drawTick();
}

function drawTick(){
  const cv=document.getElementById("c-tick"),ctx=cv.getContext("2d"),W=cv.width,H=cv.height;
  ctx.clearRect(0,0,W,H);
  if(!curTicks.length){ctx.fillStyle="#94a3b8";ctx.font="13px Tahoma";ctx.fillText("تیکی در این بازه یافت نشد.",W/2-70,H/2);return;}
  const pL=62,pR=16,pT=18,pB=26,pw=W-pL-pR,ph=H-pT-pB;
  const minT=curTicks[0][0],maxT=curTicks[curTicks.length-1][0];
  let minP=Infinity,maxP=-Infinity;
  for(const t of curTicks){if(t[1]<minP)minP=t[1];if(t[1]>maxP)maxP=t[1];}
  if(selectedTrade){minP=Math.min(minP,selectedTrade.entry_price,selectedTrade.exit_price);maxP=Math.max(maxP,selectedTrade.entry_price,selectedTrade.exit_price);}
  const mg=(maxP-minP)*0.08||0.5;minP-=mg;maxP+=mg;
  const xO=t=>pL+((t-minT)/Math.max(0.01,maxT-minT))*pw;
  const yO=p=>pT+(1-(p-minP)/Math.max(0.01,maxP-minP))*ph;
  ctx.strokeStyle="#1e293b";ctx.fillStyle="#94a3b8";ctx.font="11px Tahoma";
  for(let i=0;i<=5;i++){const p=minP+(maxP-minP)*(i/5),y=yO(p);ctx.beginPath();ctx.moveTo(pL,y);ctx.lineTo(W-pR,y);ctx.stroke();ctx.fillText(p.toFixed(2),6,y+4);}
  ctx.strokeStyle="#38bdf8";ctx.lineWidth=1.4;ctx.beginPath();
  curTicks.forEach((t,i)=>{const x=xO(t[0]),y=yO(t[1]);if(i===0)ctx.moveTo(x,y);else ctx.lineTo(x,y);});ctx.stroke();
  const drawW=(arr,dash)=>{
    ctx.save();if(dash)ctx.setLineDash([5,4]);
    for(const t of arr){
      if(t.exit_ts<minT||t.entry_ts>maxT)continue;
      const col=t.direction==="BUY"?"#22c55e":"#ef4444";
      const x1=xO(t.entry_ts),y1=yO(t.entry_price),x2=xO(t.exit_ts),y2=yO(t.exit_price);
      ctx.strokeStyle=col;ctx.lineWidth=dash?1.5:2.6;
      ctx.beginPath();ctx.moveTo(x1,y1);ctx.lineTo(x2,y2);ctx.stroke();
      ctx.fillStyle=col;
      ctx.beginPath();ctx.arc(x1,y1,dash?3.5:5,0,Math.PI*2);ctx.fill();
      ctx.beginPath();ctx.arc(x2,y2,dash?3.5:5,0,Math.PI*2);ctx.fill();
    }ctx.restore();
  };
  if(document.getElementById("chk-base").checked)drawW(DATA.base_trades.filter(t=>t.month===curMonth),true);
  if(document.getElementById("chk-conf").checked)drawW(DATA.confirm_trades.filter(t=>t.month===curMonth),false);
}

document.querySelectorAll("button[data-m]").forEach(b=>b.addEventListener("click",async()=>{
  document.querySelectorAll("button[data-m]").forEach(x=>x.classList.remove("active"));
  b.classList.add("active");curMonth=b.dataset.m;selectFirst();drawCandle();await loadTicks();
}));
document.getElementById("chk-conf").addEventListener("change",()=>{drawCandle();drawTick();});
document.getElementById("chk-base").addEventListener("change",()=>{drawCandle();drawTick();});
document.getElementById("tab-conf").addEventListener("click",()=>{listTab="conf";document.getElementById("tab-conf").classList.add("active");document.getElementById("tab-base").classList.remove("active");selectFirst();drawCandle();loadTicks();});
document.getElementById("tab-base").addEventListener("click",()=>{listTab="base";document.getElementById("tab-base").classList.add("active");document.getElementById("tab-conf").classList.remove("active");selectFirst();drawCandle();loadTicks();});
init();
</script>
</body>
</html>
""".encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            self._send(200, HTML_PAGE, "text/html; charset=utf-8")
        elif parsed.path == "/api/data":
            self._send(200, STATE["bundle_bytes"], "application/json; charset=utf-8")
        elif parsed.path == "/api/ticks":
            qs = parse_qs(parsed.query)
            month = qs.get("month", ["Sep"])[0]
            start = float(qs.get("start", ["0"])[0])
            end = float(qs.get("end", ["0"])[0])
            ticks = STATE["ticks_by_month"].get(month, [])
            ts_list = STATE["ts_by_month"].get(month, [])
            if not ticks:
                self._send(200, b'{"ticks":[]}', "application/json")
                return
            i0 = max(0, bisect.bisect_left(ts_list, start))
            i1 = min(len(ticks), bisect.bisect_right(ts_list, end))
            seg = ticks[i0:i1]
            step = max(1, len(seg) // 900)
            out = [[round(float(t.ts), 3), round((float(t.bid) + float(t.ask)) * 0.5, 3)] for t in seg[::step]]
            self._send(200, json.dumps({"ticks": out}).encode("utf-8"), "application/json")
        else:
            self._send(404, b"Not found", "text/plain")


def main():
    ap = argparse.ArgumentParser(description="Phase 10 Amir BASE vs GS-CONFIRM Live Replay App")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--symbol", default="XAUUSD_i")
    ap.add_argument("--ticks-dir", default=None)
    ap.add_argument("--amir-csv", default=str(ROOT / "ReportHistory-amir.csv"))
    ap.add_argument("--max-ticks", type=int, default=10000000)
    ap.add_argument("--ma1-win", type=int, default=850)
    ap.add_argument("--lb1", type=int, default=200)
    ap.add_argument("--avg-n", type=int, default=16)
    ap.add_argument("--sum-len", type=int, default=1000)
    ap.add_argument("--thr", type=float, default=1075.0)
    ap.add_argument("--ma2-win", type=int, default=300)
    ap.add_argument("--lb2", type=int, default=8)
    ap.add_argument("--max-wait", type=int, default=10000)
    args = ap.parse_args()

    build_bundle(args)
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"[+] Phase 10 Replay App listening on http://{args.host}:{args.port}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
