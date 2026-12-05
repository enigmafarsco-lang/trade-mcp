#!/usr/bin/env python3
"""Offline — Champions Replay Studio look, offline algorithm brain.

ظاهر: همان Champions Replay Studio (کندل‌استیک، تایم‌فریم‌ها، کارت‌ها، گزارش).
معاملات: الگوریتمِ «اپ آفلاین» (arena/2fa1e0cd) — Wave detection + ignition candles،
ورود در همان کندلِ شلیک، خروج stop/trail/timeout/eof (trades_on_bars).

تفاوت با نسخه‌ی قبل: هیچ انجین Champions اجرا نمی‌شود (نه pyramid_1r نه baseline).
فقط خواندنی است؛ ORDERS=0؛ هیچ سفارشی نمی‌رود.

    python3 scripts/champions_replay_studio.py --mt5-csv "/path/xauusd_m1_year.csv" --symbol XAUUSD_i --port 8798
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs
import datetime as dt

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import wave_studio as W  # noqa: E402  الگوریتم معاملاتی آفلاین — خودش منبع است

TF_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "H1": 3600}


def aggregate(bars, sec):
    out, cur, key = [], None, None
    for b in bars:
        ts = int(b[0]); k = ts // sec * sec
        o, h, l, c = b[1], b[2], b[3], b[4]
        if k != key:
            if cur is not None:
                out.append(cur)
            cur = [k, round(o, 2), round(h, 2), round(l, 2), round(c, 2)]; key = k
        else:
            cur[2] = max(cur[2], round(h, 2)); cur[3] = min(cur[3], round(l, 2)); cur[4] = round(c, 2)
    if cur is not None:
        out.append(cur)
    return out


def monthly_breakdown(trades):
    buckets = {}
    for t in trades:
        key = time.strftime("%Y-%m", time.gmtime(t["exit_ts"]))
        d = buckets.setdefault(key, {"n": 0, "net": 0.0, "wins": 0})
        d["n"] += 1; d["net"] += t["pnl"]
        d["wins"] += 1 if t["pnl"] > 0 else 0
    rows = []
    for k in sorted(buckets):
        d = buckets[k]
        rows.append({"month": k, "n": d["n"], "net": round(d["net"], 2),
                     "wr": round(100.0 * d["wins"] / d["n"], 1) if d["n"] else 0})
    return rows


class Studio:
    def __init__(self, a):
        self.a = a
        self.engine = a.engine
        self.symbol = a.symbol
        self.risk = a.risk
        self.usd_unit = a.usd_unit
        self.mult = a.mult
        self.window = a.window
        self.k = a.floor_k
        self.burst_mult = a.burst_mult
        self.burst_giveback = a.burst_giveback
        self.burst_stop_buf = a.burst_stop_buf
        self.side_allow = {"all": (1, -1), "buy": (1,), "sell": (-1,)}[a.sides]
        self.spread = a.spread
        self.comm = a.commission / a.usd_unit
        self._load_data(a.min_move)
        self.candles = {tf: aggregate(self.bars, sec) for tf, sec in TF_SECONDS.items()}
        self.default_tf = "M15" if len(self.bars) > 60000 else "M5"
        self.t0 = time.time()
        self._wave_cache = {}

    def _load_data(self, min_move_arg):
        p = Path(self.a.mt5_csv).expanduser()
        if not p.exists():
            raise SystemExit(f"CSV not found: {p}")
        wb, note, stats = W.load_csv(p)
        if not wb:
            raise SystemExit(f"CSV not readable: {note}")
        self.dict_bars = wb
        self.bars = [[int(b["ts"]), b["o"], b["h"], b["l"], b["c"], b.get("v", 0.0)] for b in wb]
        self.skipped = stats
        self.source = f"MT5 CSV: {p.name} — {note}"
        self.range = [int(self.bars[0][0]), int(self.bars[-1][0])]
        if min_move_arg and min_move_arg > 0:
            self.min_move = float(min_move_arg)
        else:
            # کف خودکار از نوسان (k×ATR روزانه) — نه از «تعداد سیگنال هدف»
            self.min_move = (W.vol_floor(wb, self.k)
                             if len(wb) > 200 else W.DEFAULT_MIN_MOVE)
        self.note = note

    # ---- الگوریتم «اپ آفلاین» ------------------------------------------
    def _cache(self, key, build):
        if key not in self._wave_cache:
            self._wave_cache[key] = build()
        return self._wave_cache[key]

    def waves_payload(self):
        def build():
            r = W.find_waves(self.dict_bars, mult=self.mult, window=self.window,
                             max_dur=W.DEFAULT_MAX_DUR, min_move=self.min_move)
            return {"algo": W.SCRIPT_VERSION,
                    "typical": r["typical"], "threshold": r["threshold"],
                    "min_move": self.min_move,
                    "wave_count": len(r["waves"]), "trend_count": len(r["trends"]),
                    "days": r["days"]}
        return self._cache("waves", build)

    def ignitions_payload(self):
        def build():
            d = W.detect_ignition(self.dict_bars, self.mult, self.window, self.min_move)
            return {"algo": W.SCRIPT_VERSION, "spots": d["spots"]}
        return self._cache("ignitions", build)

    # ---- موتور موج انفجاری (v2) -------------------------------------
    def _burst_waves(self):
        def build():
            return W.detect_bursts(self.dict_bars, self.burst_mult, W.BURST_DEF["look"],
                                   self.burst_giveback, W.BURST_DEF["max_dur"],
                                   min_size=self.min_move)
        return self._cache("bursts", build)

    def bursts_payload(self):
        ws = self._burst_waves()
        return {"algo": W.SCRIPT_VERSION, "engine": "burst",
                "mult": self.burst_mult, "giveback": self.burst_giveback,
                "count": len(ws),
                "stats": W.burst_time_stats(self.dict_bars, ws),
                "waves": [{**w, "ts": w["start_ts"], "side_str": "buy" if w["side"] > 0 else "sell"}
                          for w in ws[:5000]]}

    def burst_trades(self):
        def build():
            return W.burst_trades(self.dict_bars, self._burst_waves(), self.risk,
                                  self.usd_unit, spread=self.spread,
                                  commission_price=self.comm,
                                  stop_buf=self.burst_stop_buf,
                                  giveback=self.burst_giveback,
                                  side_allow=self.side_allow)
        return self._cache("burst_trades", build)

    def trades_payload(self):
        def build():
            if self.engine == "burst":
                tr = self.burst_trades()
                return {"algo": W.SCRIPT_VERSION, "engine": "burst",
                        "risk": self.risk, "usd_unit": self.usd_unit,
                        "mult": self.burst_mult, "giveback": self.burst_giveback,
                        "trades": tr, "monthly": monthly_breakdown(tr),
                        "time_stats": W.burst_time_stats(self.dict_bars, self._burst_waves())}
            tr = W.trades_on_bars(self.dict_bars, self.mult, self.window,
                                  self.min_move, self.risk, self.usd_unit,
                                  spread=self.spread, commission_price=self.comm)
            return {"algo": W.SCRIPT_VERSION, "engine": self.engine,
                    "risk": self.risk, "usd_unit": self.usd_unit,
                "floor_k": self.k, "spread": self.spread,
                "engine": self.engine, "burst_mult": self.burst_mult,
                "burst_giveback": self.burst_giveback,
                "burst_stop_buf": self.burst_stop_buf,
                    "mult": self.mult, "window": self.window, "min_move": self.min_move,
                    "trades": tr,
                    "monthly": monthly_breakdown(tr)}
        return self._cache("trades", build)

    def selection(self, frm: float, to: float) -> dict:
        sel = [b for b in self.dict_bars if frm <= b["ts"] <= to]
        lines = ["ts,iso,open,high,low,close,volume"]
        for b in sel:
            iso = dt.datetime.fromtimestamp(b["ts"], tz=dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            lines.append(f"{b['ts']:.0f},{iso},{b['o']:.3f},{b['h']:.3f},"
                         f"{b['l']:.3f},{b['c']:.3f},{b['v']:.0f}")
        text = "\n".join(lines)
        if len(sel) > 20:
            w = W.find_waves(sel, self.mult, self.window, W.DEFAULT_MAX_DUR, self.min_move)
            if self.engine == "burst":
                bw = W.detect_bursts(sel, self.burst_mult, W.BURST_DEF["look"],
                                     self.burst_giveback, W.BURST_DEF["max_dur"],
                                     min_size=self.min_move)
                tr = W.burst_trades(sel, bw, self.risk, self.usd_unit,
                                    spread=self.spread, commission_price=self.comm,
                                    stop_buf=self.burst_stop_buf, giveback=self.burst_giveback)
            else:
                tr = W.trades_on_bars(sel, self.mult, self.window, self.min_move,
                                      self.risk, self.usd_unit,
                                      spread=self.spread, commission_price=self.comm)
            ign = W.detect_ignition(sel, self.mult, self.window, self.min_move)["spots"]
        else:
            w, tr, ign = {"waves": [], "days": [], "typical": 0}, [], []
        net = round(sum(t["pnl"] for t in tr), 2)
        return {"from": frm, "to": to, "bars": len(sel),
                "ignitions": ign, "entry_mode": "ignition",
                "csv": text, "chars": len(text),
                "waves": w["waves"], "days": w.get("days", []),
                "trades": tr, "net": net,
                "wins": sum(1 for t in tr if t["pnl"] > 0),
                "losses": sum(1 for t in tr if t["pnl"] <= 0)}

    def health(self):
        """سلامت داده: اگر اینجا قرمز شد، هیچ عدد دیگری معنی ندارد (باگ B-01)."""
        import statistics as st
        ts = [b["ts"] for b in self.dict_bars]   # bars همان ردیف‌های list است
        gaps = [b - a for a, b in zip(ts, ts[1:])]
        uniq = len(set(ts))
        flags = []
        if uniq < 0.9 * len(ts):
            flags.append("زمان‌های تکراری زیاد — ستون ساعت خوانده نشده (B-01)")
        if (ts[-1] - ts[0]) / 86400.0 < 60:
            flags.append("کمتر از ۶۰ روز داده")
        if len(ts) < 60000:
            flags.append("کمتر از ۶۰ هزار کندل")
        return {"bars": len(ts), "unique_ts": uniq,
                "unique_pct": round(100.0 * uniq / max(1, len(ts)), 1),
                "days": round((ts[-1] - ts[0]) / 86400.0, 1),
                "median_gap_s": int(st.median(gaps)) if gaps else 0,
                "max_gap_s": int(max(gaps)) if gaps else 0,
                "median_range": round(st.median(b["h"] - b["l"] for b in self.dict_bars), 3),
                "note": self.note, "flags": flags, "ok": not flags}

    # ---- API payloads -----------------------------------------------------
    def meta(self):
        return {"symbol": self.symbol, "source": self.source, "bars": len(self.bars),
                "range": self.range, "timeframes": list(TF_SECONDS),
                "default_tf": self.default_tf,
                "mult": self.mult, "window": self.window, "min_move": self.min_move,
                "risk": self.risk, "usd_unit": self.usd_unit,
                "floor_k": self.k, "spread": self.spread,
                "engine": self.engine, "burst_mult": self.burst_mult,
                "burst_giveback": self.burst_giveback,
                "burst_stop_buf": self.burst_stop_buf,
                "wave_algo": W.SCRIPT_VERSION}


HTML = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Champions Replay Studio</title>
<style>
:root{--bg:#0b1220;--panel:#101a2e;--line:rgba(148,163,184,.18);--text:#dbe6fb;--sub:#8ea3c4;--green:#10b981;--red:#f43f5e;--accent:#3b82f6;--mono:ui-monospace,Menlo,Consolas,monospace}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,Segoe UI,Roboto,sans-serif}
header{display:flex;flex-wrap:wrap;gap:10px;align-items:center;padding:12px 16px;border-bottom:1px solid var(--line);background:var(--panel)}
header h1{font-size:16px;margin:0 14px 0 0}
.badge{font-size:12px;color:var(--sub)}
select,button{background:#0b1220;color:var(--text);border:1px solid var(--line);border-radius:8px;padding:6px 10px;font-size:13px;cursor:pointer}
button:hover,select:hover{border-color:var(--accent)}
.cards{display:flex;flex-wrap:wrap;gap:10px;padding:12px 16px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:10px 14px;min-width:110px}
.card .k{font-size:11px;color:var(--sub)}.card .v{font-size:18px;font-weight:600;font-family:var(--mono)}
.pos{color:var(--green)}.neg{color:var(--red)}
#chartWrap{position:relative;margin:0 16px;border:1px solid var(--line);border-radius:10px;background:#0a0f1c;overflow:hidden}
#chart{display:block;width:100%;height:56vh;cursor:crosshair}
#toolbar{position:absolute;top:8px;left:8px;display:flex;gap:6px;z-index:5}
#readout{position:absolute;top:8px;right:8px;font-family:var(--mono);font-size:12px;color:var(--sub);background:rgba(11,18,32,.8);padding:4px 8px;border-radius:6px;z-index:5;pointer-events:none}
#hint{position:absolute;bottom:6px;left:8px;font-size:11px;color:var(--sub);z-index:5;pointer-events:none}
#selbox{position:absolute;border:1px dashed #3b82f6;background:rgba(59,130,246,.14);pointer-events:none;display:none;z-index:4}
.grid{display:grid;grid-template-columns:1.2fr .8fr;gap:12px;padding:12px 16px}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px}
.panel h2{font-size:13px;margin:0 0 8px;color:var(--sub);font-weight:600}
table{width:100%;border-collapse:collapse;font-family:var(--mono);font-size:12px}
th,td{padding:4px 6px;text-align:right;border-bottom:1px solid var(--line);white-space:nowrap}
th{color:var(--sub);font-weight:500}td:first-child,th:first-child{text-align:left}
#tradeList{max-height:340px;overflow:auto}
tr.trade{cursor:pointer}tr.trade:hover{background:rgba(59,130,246,.12)}tr.trade.sel{background:rgba(59,130,246,.22)}
#report{font-family:var(--mono);font-size:12px;white-space:pre-wrap;max-height:340px;overflow:auto;color:var(--text)}
#selpre{margin:0;background:#0a0f1c;border:1px solid var(--line);border-radius:8px;padding:8px;font-size:11px;direction:ltr;text-align:left;max-height:240px;overflow:auto;color:var(--sub);font-family:var(--mono)}
#selwrap{margin:0 16px 16px}
.monthly{margin:0 16px 16px}
tr.zero td{color:#fb923c}
.wavewrap{margin:0 16px 16px}
.wavewrap .list{max-height:300px;overflow:auto}
#toast{position:fixed;bottom:16px;left:50%;transform:translateX(-50%);background:#16314f;border:1px solid #2a5b91;padding:8px 16px;border-radius:8px;opacity:0;transition:opacity .2s;pointer-events:none;z-index:20;font-size:13px}
#toast.on{opacity:1}
@media(max-width:900px){.grid{grid-template-columns:1fr}}
</style></head>
<body>
<header>
  <h1>📈 Champions Replay Studio</h1>
  <span class="badge" id="meta">loading…</span>
  <span style="flex:1"></span>
  <label class="badge">timeframe <select id="tf"></select></label>
  <label class="badge"><input type="checkbox" id="showTr" checked> trades</label>
  <label class="badge"><input type="checkbox" id="showIgn" checked> waves (offline algo)</label>
  <span class="badge" id="wavebuild" style="color:#38bdf8"></span>
  <span class="badge" style="color:#fbbf24">ORDERS=0 read-only</span>
  <button id="resetZoom">Reset zoom</button>
</header>
<div class="cards" id="cards"></div>
<div id="chartWrap">
  <div id="toolbar"><button id="zoomIn">＋</button><button id="zoomOut">－</button></div>
  <div id="selbox"></div>
  <canvas id="chart"></canvas>
  <div id="readout"></div>
  <div id="hint">drag = select region · shift+drag = pan · wheel = zoom · double-click = zoom to selection</div>
</div>
<div class="panel" id="timespanel" style="margin:0 16px 16px"><div id="times"></div></div>
<div class="panel" id="selwrap"><h2>Region selection</h2>
  <div id="selkv" class="badge">Drag a region on the chart — its candles, waves, ignitions, trades and net will appear here.</div>
  <div style="margin:8px 0"><button id="copycsv">Copy CSV</button> <button id="copyjson">Copy JSON</button> <button id="zoomsel">Zoom to selection</button></div>
  <pre id="selpre">—</pre>
</div>
<div class="grid">
  <div class="panel"><h2>Trades <span id="tradeCount" class="badge"></span></h2><div id="tradeList"></div></div>
  <div class="panel"><h2>Trade report</h2><div id="report">Click a trade (row or chart dot) to see entry → exit, stop, lots, pnl, R, hold and exit reason.</div></div>
</div>
<div class="panel monthly"><h2>Monthly breakdown</h2><div id="monthly"></div></div>
<div class="panel wavewrap"><h2>Waves day-by-day — offline algorithm (wave_studio) <span id="wcount" class="badge"></span></h2>
  <div class="list"><table id="waveDays"><thead><tr><th>day</th><th>bars</th><th>waves</th><th>ign</th><th>up/dn</th><th>biggest</th><th>total</th></tr></thead><tbody></tbody></table></div></div>
<div id="toast"></div>
<script>
let META=null, CANDLES=[], TF=null, TRADES=[], TRISK=50, MONTHLY=[], IGN=[], WAVES=null;
let view={start:0,count:220}, hover=null, selected=null, dpr=window.devicePixelRatio||1;
let sel=null, SELCACHE=null, LAST=null;
const cv=document.getElementById('chart'), ctx=cv.getContext('2d');
const $=id=>document.getElementById(id);
const PT=10, PB=22;
function fmt$(x){if(x==null)return '–';const s=x<0?'−':'+';return s+'$'+Math.abs(x).toFixed(2);}
function cls(x){return x>0?'pos':(x<0?'neg':'');}
function tsStr(ts,full){const d=new Date(ts*1000);const p=n=>String(n).padStart(2,'0');
  return full?d.getUTCFullYear()+'-'+p(d.getUTCMonth()+1)+'-'+p(d.getUTCDate())+' '+p(d.getUTCHours())+':'+p(d.getUTCMinutes())
             :p(d.getUTCMonth()+1)+'-'+p(d.getUTCDate())+' '+p(d.getUTCHours())+':'+p(d.getUTCMinutes());}
async function j(url){const r=await fetch(url);return r.json();}
function toast(msg){const t=$('toast');t.textContent=msg;t.classList.add('on');setTimeout(()=>t.classList.remove('on'),2200);}
function lowerBound(arr,ts){let lo=0,hi=arr.length;while(lo<hi){const m=(lo+hi)>>1;if(arr[m][0]<ts)lo=m+1;else hi=m;}return lo;}
function idxForTime(ts){if(!CANDLES.length)return 0;const i=lowerBound(CANDLES,ts);return Math.min(i,CANDLES.length-1);}

async function loadHealth(){try{const h=await j('/api/health');
  const el=$('health');
  el.innerHTML=(h.ok?'🟢 data ok':'🔴 DATA PROBLEM')+
    (META&&META.usd_unit===10?' · ⚠ usd_unit=10 (XAUUSD واقعی ۱۰۰ است؛ دلارها ۱۰× کوچک‌ترند)':'')+
    ` · ${h.unique_pct}% unique ts · ${h.days}d · gap med ${h.median_gap_s}s max ${h.max_gap_s}s · range med $${h.median_range}`+
    (h.flags.length?` · <b>${h.flags.join(' · ')}</b>`:'');
  el.style.color=h.ok?'#10b981':'#f43f5e';}catch(e){}}
async function loadMeta(){META=await j('/api/meta');
  $('meta').textContent=`${META.symbol} · ${META.source} · ${META.bars.toLocaleString()} M1 bars · ${tsStr(META.range[0],true)} → ${tsStr(META.range[1],true)} UTC`;
  const ts=$('tf');ts.innerHTML='';META.timeframes.forEach(t=>{const o=document.createElement('option');o.value=t;o.textContent=t;ts.appendChild(o);});
  TF=META.default_tf;ts.value=TF;
  if(META.wave_algo)$('wavebuild').textContent='algo '+META.wave_algo+` · engine ${META.engine||'ignition'}`+
   (META.engine==='burst'?` · burst mult ${META.burst_mult} · giveback ${META.burst_giveback}`:` · mult ${META.mult} · win ${META.window}s`)+
   ` · floor $${META.min_move} · risk $${META.risk} · spread $${META.spread}`;
  await loadWaves();
  await loadCandles();
  await loadTrades();
}
async function loadWaves(){try{const [w,ig]=await Promise.all([j('/api/waves'),j('/api/ignitions')]);
  WAVES=w;IGN=ig.spots||[];renderWaveDays();draw();}catch(e){$('wavebuild').textContent='waves: error';}}
function renderWaveDays(){const tb=$('waveDays').querySelector('tbody');const d=WAVES&&WAVES.days||[];
  $('wcount').textContent=`(${d.length} days · ${WAVES?WAVES.wave_count:0} waves · ${IGN.length} ignitions · threshold ${WAVES?WAVES.threshold:'–'}$)`;
  const iso=ts=>new Date(ts*1000).toISOString().slice(0,10);
  const ignByDay={};IGN.forEach(s=>{const k=iso(s.ts);ignByDay[k]=(ignByDay[k]||0)+1;});
  let h='';d.forEach(r=>{h+=`<tr class="${r.waves?'':'zero'}"><td>${r.date}</td><td>${r.bars}</td><td>${r.waves}</td><td>${ignByDay[r.date]||0}</td><td>${r.up}/${r.down}</td><td>${r.biggest.toFixed(2)}</td><td>${r.total_move.toFixed(1)}</td></tr>`;});
  tb.innerHTML=h;}
async function loadCandles(){const d=await j('/api/candles?tf='+TF);CANDLES=d.candles;
  view.count=Math.min(220,CANDLES.length);view.start=Math.max(0,CANDLES.length-view.count);draw();}
async function loadTrades(){const d=await j('/api/trades');
  TRADES=d.trades||[];TRISK=d.risk||50;MONTHLY=d.monthly||[];
  if(d.time_stats)renderTimeStats(d.time_stats);
  renderCards();renderTrades();renderMonthly();draw();}

function summaryStats(){const n=TRADES.length;let net=0,wins=0,gp=0,gl=0,cum=0,peak=0,dd=0;
  TRADES.forEach(t=>{net+=t.pnl;cum+=t.pnl;if(t.pnl>0){wins++;gp+=t.pnl;}else{gl+=-t.pnl;}if(cum>peak)peak=cum;const d=peak-cum;if(d>dd)dd=d;});
  const pf=gl>0?gp/gl:(gp>0?Infinity:0);const expR=n?(net/n)/TRISK:0;
  return {n,net,wins,pf,dd,expR,winPct:n?100*wins/n:0};}
function renderCards(){const c=$('cards');const s=summaryStats();
  if(!s.n){c.innerHTML=`<div class="card"><div class="k">status</div><div class="v" style="font-size:13px">no trades</div></div>`;return;}
  const pfTxt=s.pf===Infinity?'∞':s.pf.toFixed(2);
  const items=[['net',fmt$(s.net),cls(s.net)],['PF',pfTxt,''],['max DD','$'+s.dd.toFixed(0),'neg'],
    ['trades',s.n,''],['win %',s.winPct.toFixed(1),''],['exp R',s.expR.toFixed(3),cls(s.expR)]];
  c.innerHTML=items.map(([k,v,cl])=>`<div class="card"><div class="k">${k}</div><div class="v ${cl}">${v}</div></div>`).join('');}

function renderTrades(){const el=$('tradeList');$('tradeCount').textContent=TRADES.length?`(${TRADES.length})`:'';
  if(!TRADES.length){el.innerHTML='<div class="badge">No trades — the offline algorithm found no ignition entries in this data.</div>';return;}
  let h='<table><thead><tr><th>#</th><th>side</th><th>entry→exit</th><th>net</th><th>R</th><th>reason</th></tr></thead><tbody>';
  TRADES.forEach((t,i)=>{const r=TRISK>0?t.pnl/TRISK:0;
    h+=`<tr class="trade${selected===i?' sel':''}" data-i="${i}"><td>${i+1}</td><td class="${t.side==='buy'?'pos':'neg'}">${t.side}</td><td>${tsStr(t.entry_ts)}→${tsStr(t.exit_ts)}</td><td class="${cls(t.pnl)}">${fmt$(t.pnl)}</td><td>${r.toFixed(2)}</td><td>${t.reason}</td></tr>`;});
  h+='</tbody></table>';el.innerHTML=h;
  el.querySelectorAll('tr.trade').forEach(r=>r.addEventListener('click',()=>selectTrade(+r.dataset.i,true)));}

function renderTimeStats(ts){const el=$('times');if(!el)return;
  if(!ts||!ts.by_session){el.innerHTML='';return;}
  const rows=(title,obj)=>{let h=`<h3 style="font-size:12px;margin:8px 0 4px;color:#8ea3c4">${title}</h3>`;
    h+='<table><thead><tr><th>group</th><th>n</th><th>med size</th><th>med dur</th><th>up %</th></tr></thead><tbody>';
    Object.entries(obj).forEach(([k,v])=>{h+=`<tr><td>${k}</td><td>${v.n}</td><td>${v.med_size}</td><td>${v.med_dur}m</td><td>${v.up_share}</td></tr>`;});
    return h+'</tbody></table>';};
  el.innerHTML=`<h2>Wave time statistics <span class="badge">(${ts.total} waves)</span></h2>`+
    rows('session',ts.by_session)+rows('weekday',ts.by_weekday)+rows('session / side',ts.by_session_side);}
function renderMonthly(){const el=$('monthly');if(!MONTHLY.length){el.innerHTML='';return;}
  let h='<table><thead><tr><th>month</th><th>n</th><th>net</th><th>win %</th></tr></thead><tbody>';
  MONTHLY.forEach(m=>{h+=`<tr><td>${m.month}</td><td>${m.n}</td><td class="${cls(m.net)}">${fmt$(m.net)}</td><td>${m.wr}</td></tr>`;});
  el.innerHTML=h+'</tbody></table>';}

function selectTrade(i,jump){selected=i;const t=TRADES[i];if(!t)return;
  if(jump){const idx=idxForTime(t.entry_ts);view.start=Math.max(0,Math.min(idx-Math.floor(view.count/2),CANDLES.length-view.count));}
  const r=TRISK>0?(t.pnl/TRISK).toFixed(3):'–';
  $('report').textContent=
`Trade #${i+1}  [offline · ignition entry]  ${t.side.toUpperCase()}
Entry : ${t.entry}   @ ${tsStr(t.entry_ts,true)} UTC
Exit  : ${t.exit}   @ ${tsStr(t.exit_ts,true)} UTC
Stop  : ${t.stop}   stop dist $${(t.stop_dist||0).toFixed(2)}
Volume: ${t.lots} lots   initial risk $${TRISK.toFixed(2)}
Net   : ${fmt$(t.pnl)}   R = ${r}   hold ${Math.round((t.hold||0)/60)}m
Exit reason: ${t.reason||'–'}`;
  renderTrades();draw();}

// ---- chart ------------------------------------------------------------
function resize(){const w=cv.clientWidth,h=cv.clientHeight;cv.width=w*dpr;cv.height=h*dpr;ctx.setTransform(dpr,0,0,dpr,0,0);draw();}
function draw(){const W=cv.clientWidth,H=cv.clientHeight;ctx.clearRect(0,0,W,H);
  if(!CANDLES.length)return;
  const padR=64,padB=PB,padT=PT,padL=8;const plotW=W-padR-padL,plotH=H-padB-padT;
  view.start=Math.max(0,Math.min(view.start,CANDLES.length-1));
  view.count=Math.max(20,Math.min(view.count,CANDLES.length));
  if(view.start+view.count>CANDLES.length)view.start=CANDLES.length-view.count;
  const s=view.start,n=view.count;const vis=CANDLES.slice(s,s+n);
  let lo=Infinity,hi=-Infinity;vis.forEach(c=>{lo=Math.min(lo,c[3]);hi=Math.max(hi,c[2]);});
  const TR=$('showTr').checked?TRADES:[];
  TR.forEach(t=>{const ei=idxForTime(t.entry_ts),xi=idxForTime(t.exit_ts);
    if((ei>=s-2&&ei<=s+n+2)||(xi>=s-2&&xi<=s+n+2)){lo=Math.min(lo,t.entry,t.exit);hi=Math.max(hi,t.entry,t.exit);}});
  const pad=(hi-lo)*0.08||1;lo-=pad;hi+=pad;
  const x=i=>padL+(i-s+0.5)*plotW/n;const y=p=>padT+(hi-p)*plotH/(hi-lo);
  // grid + price axis
  ctx.font='11px '+getComputedStyle(document.body).fontFamily;ctx.fillStyle='#8ea3c4';ctx.strokeStyle='rgba(148,163,184,.12)';ctx.lineWidth=1;
  for(let g=0;g<=5;g++){const p=lo+(hi-lo)*g/5;const yy=y(p);ctx.beginPath();ctx.moveTo(padL,yy);ctx.lineTo(W-padR,yy);ctx.stroke();ctx.fillText(p.toFixed(2),W-padR+6,yy+4);}
  // time axis
  const step=Math.max(1,Math.floor(n/6));
  for(let i=s;i<s+n;i+=step){const xx=x(i);ctx.fillText(tsStr(CANDLES[i][0]),xx-30,H-6);}
  // candles
  const cw=Math.max(1,plotW/n*0.7);
  for(let i=s;i<s+n;i++){const c=CANDLES[i];const up=c[4]>=c[1];const col=up?'#10b981':'#f43f5e';
    const xx=x(i);ctx.strokeStyle=col;ctx.beginPath();ctx.moveTo(xx,y(c[2]));ctx.lineTo(xx,y(c[3]));ctx.stroke();
    ctx.fillStyle=col;const yo=y(c[1]),yc=y(c[4]);const top=Math.min(yo,yc),hgt=Math.max(1,Math.abs(yc-yo));
    ctx.fillRect(xx-cw/2,top,cw,hgt);}
  // trade markers
  TR.forEach((t,i)=>{const ei=idxForTime(t.entry_ts),xi=idxForTime(t.exit_ts);
    if(ei<s-2&&xi<s-2)return;if(ei>s+n+2&&xi>s+n+2)return;
    const ex=x(ei),ey=y(t.entry),xx=x(xi),xy=y(t.exit);const col=t.side==='buy'?'#10b981':'#f43f5e';
    const ti=TRADES.indexOf(t);
    ctx.save();ctx.strokeStyle=col;ctx.setLineDash([4,3]);ctx.lineWidth=selected===ti?2:1.2;
    ctx.beginPath();ctx.moveTo(ex,ey);ctx.lineTo(xx,xy);ctx.stroke();ctx.setLineDash([]);
    ctx.fillStyle=col;ctx.beginPath();ctx.arc(ex,ey,selected===ti?5:3.5,0,7);ctx.fill();
    ctx.beginPath();ctx.arc(xx,xy,selected===ti?5:3.5,0,7);ctx.strokeStyle=col;ctx.lineWidth=1.5;ctx.stroke();
    const mx=(ex+xx)/2,my=(ey+xy)/2;ctx.font='11px monospace';ctx.fillStyle=t.pnl>=0?'#10b981':'#f43f5e';
    ctx.fillText(fmt$(t.pnl),mx-20,my-6);ctx.restore();});
  // کندل‌های «شلیک» الگوریتم آفلاین
  if($('showIgn').checked){
    const bLo=vis[0][0],bHi=vis[vis.length-1][0];
    IGN.forEach(sp=>{if(sp.ts<bLo||sp.ts>bHi)return;
      const i=idxForTime(sp.ts);if(i<s-1||i>s+n)return;
      const xx=x(i);const yy=y(CANDLES[i][2])-5;
      ctx.fillStyle=sp.side==='up'?'rgba(16,185,129,.85)':'rgba(244,63,94,.85)';
      ctx.beginPath();ctx.moveTo(xx,yy);ctx.lineTo(xx-4,yy-6);ctx.lineTo(xx+4,yy-6);ctx.fill();});}
  // crosshair
  if(hover){const {mx,my}=hover;ctx.strokeStyle='rgba(219,230,251,.3)';ctx.setLineDash([3,3]);
    ctx.beginPath();ctx.moveTo(mx,padT);ctx.lineTo(mx,H-padB);ctx.moveTo(padL,my);ctx.lineTo(W-padR,my);ctx.stroke();ctx.setLineDash([]);
    const i=Math.round(s+(mx-padL)/plotW*n-0.5);if(i>=s&&i<s+n){const c=CANDLES[i];
      $('readout').textContent=`${tsStr(c[0],true)}  O${c[1]} H${c[2]} L${c[3]} C${c[4]}`;}}
}
function drawSelBox(){const box=$('selbox');if(!sel){box.style.display='none';return;}
  const x1=Math.min(sel.x1,sel.x2),x2=Math.max(sel.x1,sel.x2);
  box.style.display='block';box.style.left=x1+'px';box.style.top=PT+'px';
  box.style.width=Math.max(1,x2-x1)+'px';box.style.height=(cv.clientHeight-PT-PB)+'px';}
function pxToIndex(px){const W=cv.clientWidth,padL=8,padR=64,n=view.count;
  const plotW=W-padL-padR;const s=view.start;
  return Math.max(0,Math.min(CANDLES.length-1, s+Math.floor((px-padL)/plotW*n)));}
async function selectRange(i1,i2){
  const a=Math.min(i1,i2),b=Math.max(i1,i2);
  const frm=CANDLES[a][0],to=CANDLES[b][0]; LAST={start:a,to:b};
  $('selkv').textContent='reading…';
  try{
    const d=await j('/api/selection?from='+Math.floor(frm)+'&to='+Math.ceil(to));
    SELCACHE=d;
    $('selkv').innerHTML=`${tsStr(d.from,true)} → ${tsStr(d.to,true)}<br>`+
      `bars <b>${d.bars}</b> · ignitions <b>${(d.ignitions||[]).length}</b> · waves <b>${(d.waves||[]).length}</b> · trades <b>${d.trades.length}</b> · net <b class="${d.net>0?'pos':'neg'}">${fmt$(d.net)}</b>`;
    $('selpre').textContent=d.csv.slice(0,3000)+(d.chars>3000?'\n…':'');
    try{await navigator.clipboard.writeText(d.csv);toast(`${d.bars} candles copied`);}
    catch(_){toast(`${d.bars} candles ready (Copy CSV button)`);}
  }catch(err){$('selkv').textContent='error: '+err.message;}
}
function zoomToSel(){if(!LAST){toast('Drag a region first');return;}
  view.start=LAST.start;view.count=Math.max(20,LAST.to-LAST.start+1);
  sel=null;drawSelBox();draw();toast('Zoomed to selection');}
// ---- interaction ------------------------------------------------------
let dragging=false,dragX=0,dragStart=0,dragMode='sel';
cv.addEventListener('mousedown',e=>{dragging=true;dragX=e.clientX;dragStart=view.start;
  const r=cv.getBoundingClientRect();const mx=e.clientX-r.left;
  if(e.shiftKey){dragMode='pan';}else{dragMode='sel';sel={x1:mx,x2:mx};drawSelBox();}});
window.addEventListener('mouseup',e=>{dragging=false;
  if(dragMode==='sel'&&sel){const r=cv.getBoundingClientRect();const mx=e.clientX-r.left;
    sel.x2=mx;drawSelBox();
    if(Math.abs(sel.x2-sel.x1)>8){selectRange(pxToIndex(sel.x1),pxToIndex(sel.x2));}
    else{sel=null;drawSelBox();}}});
cv.addEventListener('mousemove',e=>{const r=cv.getBoundingClientRect();const mx=e.clientX-r.left,my=e.clientY-r.top;
  if(dragging){
    if(dragMode==='pan'){const plotW=cv.clientWidth-72;const per=plotW/view.count;view.start=dragStart-Math.round((e.clientX-dragX)/per);draw();}
    else{sel.x2=mx;drawSelBox();}
    return;}
  hover={mx,my};draw();});
cv.addEventListener('mouseleave',()=>{hover=null;$('readout').textContent='';draw();});
cv.addEventListener('wheel',e=>{e.preventDefault();const r=cv.getBoundingClientRect();const mx=e.clientX-r.left;
  const plotW=cv.clientWidth-72;const frac=(mx-8)/plotW;const anchor=view.start+frac*view.count;
  const f=e.deltaY>0?1.2:1/1.2;view.count=Math.round(view.count*f);view.start=Math.round(anchor-frac*view.count);draw();},{passive:false});
cv.addEventListener('dblclick',()=>{if(LAST)zoomToSel();});
$('copycsv').addEventListener('click',()=>{if(!SELCACHE)return toast('Drag a region first');
  navigator.clipboard.writeText(SELCACHE.csv).then(()=>toast('CSV copied')).catch(()=>toast('copy failed'));});
$('copyjson').addEventListener('click',()=>{if(!SELCACHE)return toast('Drag a region first');
  const d=SELCACHE;const payload={from:d.from,to:d.to,bars:d.bars,ignitions:d.ignitions,waves:d.waves,
    trades:d.trades,net:d.net,wins:d.wins,losses:d.losses};
  navigator.clipboard.writeText(JSON.stringify(payload,null,1)).then(()=>toast('JSON copied')).catch(()=>toast('copy failed'));});
$('zoomsel').addEventListener('click',zoomToSel);
$('tf').addEventListener('change',async e=>{TF=e.target.value;await loadCandles();});
$('resetZoom').addEventListener('click',()=>{view.count=Math.min(220,CANDLES.length);view.start=CANDLES.length-view.count;draw();});
$('zoomIn').addEventListener('click',()=>{view.count=Math.round(view.count/1.3);draw();});
$('zoomOut').addEventListener('click',()=>{view.count=Math.round(view.count*1.3);draw();});
$('showIgn').addEventListener('change',draw);
$('showTr').addEventListener('change',draw);
window.addEventListener('resize',resize);
loadHealth();loadMeta().then(resize);
</script>
</body></html>"""


def make_handler(studio):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):  # quiet
            pass

        def _send(self, code, body, ctype):
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Waves-Algo", W.SCRIPT_VERSION)
            self.end_headers()
            self.wfile.write(data)

        def do_HEAD(self):
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if u.path == "/":
                self._send(200, HTML, "text/html; charset=utf-8")
            elif u.path == "/api/meta":
                self._send(200, json.dumps(studio.meta()), "application/json")
            elif u.path == "/api/candles":
                tf = (q.get("tf") or [studio.default_tf])[0]
                tf = tf if tf in TF_SECONDS else studio.default_tf
                self._send(200, json.dumps({"tf": tf, "candles": studio.candles[tf]}), "application/json")
            elif u.path == "/api/waves":
                self._send(200, json.dumps(studio.waves_payload()), "application/json")
            elif u.path == "/api/ignitions":
                self._send(200, json.dumps(studio.ignitions_payload()), "application/json")
            elif u.path == "/api/health":
                self._send(200, json.dumps(studio.health()), "application/json")
            elif u.path == "/api/bursts":
                self._send(200, json.dumps(studio.bursts_payload()), "application/json")
            elif u.path == "/api/trades":
                self._send(200, json.dumps(studio.trades_payload()), "application/json")
            elif u.path == "/api/selection":
                try:
                    frm = float((q.get("from") or ["0"])[0]); to = float((q.get("to") or ["0"])[0])
                except ValueError:
                    self._send(400, json.dumps({"error": "bad from/to"}), "application/json")
                    return
                if to < frm:
                    frm, to = to, frm
                self._send(200, json.dumps(studio.selection(frm, to)), "application/json")
            else:
                self._send(404, json.dumps({"error": "not found"}), "application/json")

    return H


def main():
    ap = argparse.ArgumentParser(description="Champions Replay Studio — offline (wave_studio) trading algorithm, champion look. ORDERS=0.")
    ap.add_argument("--mt5-csv", "--csv", dest="mt5_csv", required=True, help="path to your MT5 CSV export (M1)")
    ap.add_argument("--symbol", default="XAUUSD_i")
    ap.add_argument("--mult", type=float, default=W.DEFAULT_MULT)
    ap.add_argument("--window", type=float, default=W.DEFAULT_WINDOW)
    ap.add_argument("--min-move", type=float, default=0.0,
                    help="0 = automatic floor = k x median daily ATR")
    ap.add_argument("--floor-k", type=float, default=0.10,
                    help="hard floor = floor_k x median daily ATR (0.05=greedy, 0.15=selective)")
    ap.add_argument("--spread", type=float, default=0.30, help="round-turn spread in price units")
    ap.add_argument("--engine", choices=("ignition", "burst"), default="ignition",
                    help="ignition = legacy candle engine; burst = start/end-of-wave engine")
    ap.add_argument("--burst-mult", type=float, default=W.BURST_DEF["mult"],
                    help="burst threshold: bar range >= mult x rolling median")
    ap.add_argument("--burst-giveback", type=float, default=W.BURST_DEF["giveback"],
                    help="wave ends when this share of the wave is given back")
    ap.add_argument("--burst-stop-buf", type=float, default=W.BURST_DEF["stop_buf"],
                    help="stop buffer beyond the wave origin, in wave-size units")
    ap.add_argument("--sides", choices=("all", "buy", "sell"), default="all")
    ap.add_argument("--commission", type=float, default=7.0, help="USD per lot, round turn")
    ap.add_argument("--risk", type=float, default=50.0, help="USD risk per trade")
    ap.add_argument("--usd-unit", type=float, default=10.0)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8798)
    a = ap.parse_args()
    studio = Studio(a)
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(studio))
    print(f"\n  Champions Replay Studio — offline algorithm — {studio.symbol} · {studio.source}")
    print(f"  {len(studio.bars):,} M1 bars · waves algo {W.SCRIPT_VERSION} · mult {studio.mult} · window {studio.window}s · floor ${studio.min_move:.2f}")
    print(f"  costs: spread ${studio.spread:.2f}/RT · commission ${studio.comm * studio.usd_unit:.2f}/lot/RT · risk ${studio.risk}/trade")
    if studio.engine == "burst":
        print(f"  engine: BURST · mult {studio.burst_mult} · giveback {studio.burst_giveback} · "
              f"stop_buf {studio.burst_stop_buf} · sides {studio.a.sides}")
    print(f"  Open:  http://127.0.0.1:{a.port}   (read-only, ORDERS=0)\n", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped.")


if __name__ == "__main__":
    main()
