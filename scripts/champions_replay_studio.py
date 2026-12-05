#!/usr/bin/env python3
"""Offline Champions Replay Studio — a read-only web chart of the champion algorithm.

Replays the champion engine (baseline + pyramid_1r) on YOUR recorded data and draws
a candlestick chart with every trade marked: filled dot = entry, hollow dot = exit,
dashed span in the side's colour, and a $P&L label. Click a trade to inspect it.

Data sources (pick one):
  --mt5-csv  /path/to/xauusd_m1_year.csv     (your MT5 export, a full year)
  --logs-dir ~/trade-mcp-live/logs           (recorded s1_ticks_*.jsonl)

Zero third-party dependencies (Python stdlib + the vendored engine). ORDERS=0.
The chart appears immediately; trades stream in as the replay finishes and are
cached, so the next launch is instant.

    python3 scripts/champions_replay_studio.py --mt5-csv "$CSV" --port 8796
then open the printed URL. Bind 0.0.0.0 so it also works through a proxy/preview.
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import champions_offline_report as cor  # noqa: E402  (sets up KIT/snapshot paths)
import wave_studio as W  # noqa: E402  الگوریتم «اپ آفلاین» — یک منبع، همین‌جا هم بالا می‌آید

TF_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "H1": 3600}
STUDIO_CACHE = "champions_studio_cache.json"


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
        key = time.strftime("%Y-%m", time.gmtime(t["closed_at"]))
        d = buckets.setdefault(key, {"n": 0, "net": 0.0, "wins": 0, "pyr": 0})
        d["n"] += 1; d["net"] += t["net_after_cost_usd"]
        d["wins"] += 1 if t["net_after_cost_usd"] > 0 else 0
        d["pyr"] += 1 if t.get("legs_count", 1) > 1 else 0
    rows = []
    for k in sorted(buckets):
        d = buckets[k]
        rows.append({"month": k, "n": d["n"], "net": round(d["net"], 2),
                     "wr": round(100.0 * d["wins"] / d["n"], 1) if d["n"] else 0, "pyr": d["pyr"]})
    return rows


class Studio:
    def __init__(self, a):
        self.a = a
        self.symbol = a.symbol
        self.capital = a.capital
        self.risk = a.risk_pct
        self.commission = a.commission
        self.variants = list(a.variants)
        self.results = {}
        self.status = {v: {"state": "queued"} for v in self.variants}
        self.lock = threading.Lock()
        self.data_path = None
        self.data_sig = ""
        self._load_data()
        self.min_h1_atr = a.min_h1_atr
        if self.min_h1_atr is None:
            self.min_h1_atr = 5.0 if "XAU" in self.symbol.upper() else self.median_close * 0.0015
        self.candles = {tf: aggregate(self.bars, sec) for tf, sec in TF_SECONDS.items()}
        self.default_tf = "M15" if len(self.bars) > 60000 else "M5"
        self._load_caches()
        self.pending = [v for v in self.variants if v not in self.results]
        self.t0 = time.time()
        # ── الگوریتم «اپ آفلاین» (wave_studio) روی همین داده ─────────────
        self._wave_bars = None
        self._wave_floor = None
        self._wave_cache = {}

    def _load_data(self):
        a = self.a
        if a.mt5_csv:
            p = Path(a.mt5_csv).expanduser()
            if not p.exists():
                raise SystemExit(f"CSV not found: {p}")
            self.bars, self.spreads, meta = cor.load_m1_any(p, 0.30)
            self.spec = cor.load_spec(p, a.spec)
            self.data_path = p
            st = p.stat()
            self.data_sig = f"{p.resolve()}|{st.st_size}|{int(st.st_mtime)}"
            self.source = f"MT5 CSV: {p.name}"
        elif a.logs_dir:
            ld = Path(a.logs_dir).expanduser()
            files = sorted(ld.glob(f"s1_ticks_{self.symbol}_*.jsonl*"))
            if not files:
                raise SystemExit(f"No s1_ticks_{self.symbol}_*.jsonl in {ld}")
            self.bars, self.spreads, meta = cor.load_s1_ticks(files)
            self.spec = cor.load_spec(files[0], a.spec)
            self.data_path = ld
            self.data_sig = "logs|" + "|".join(f"{f.name}:{f.stat().st_size}" for f in files)
            self.source = f"recorded ticks: {len(files)} files"
        else:
            raise SystemExit("Provide --mt5-csv or --logs-dir")
        if not self.bars:
            raise SystemExit("No bars loaded.")
        self.median_close = sorted(b[4] for b in self.bars)[len(self.bars) // 2]
        self.range = [int(self.bars[0][0]), int(self.bars[-1][0])]

    # ---- caches -----------------------------------------------------------
    def _key(self, name):
        return json.dumps({"sig": self.data_sig, "variant": name, "capital": self.capital,
                           "risk": self.risk, "commission": self.commission,
                           "min_h1_atr": self.min_h1_atr}, sort_keys=True)

    def _load_caches(self):
        # 1) reuse the offline report's whole-list cache if it matches
        try:
            p = Path("champions_year_cache.json")
            if p.exists() and self.data_path is not None and self.data_path.is_file():
                d = json.loads(p.read_text())
                k = d.get("key", {})
                st = self.data_path.stat()
                if (k.get("file") == str(self.data_path.resolve()) and k.get("size") == st.st_size
                        and k.get("mtime") == int(st.st_mtime) and k.get("capital") == self.capital
                        and k.get("risk") == self.risk and k.get("commission") == self.commission):
                    for r in d.get("results", []):
                        if r["variant"] in self.variants:
                            self.results[r["variant"]] = {"summary": r["summary"], "trades": r["trades"]}
                            self.status[r["variant"]] = {"state": "done", "elapsed": r.get("elapsed", 0), "from": "report-cache"}
        except Exception:
            pass
        # 2) studio per-variant cache
        try:
            p = Path(STUDIO_CACHE)
            if p.exists():
                d = json.loads(p.read_text())
                for name in self.variants:
                    if name in self.results:
                        continue
                    r = d.get(self._key(name))
                    if r:
                        self.results[name] = r
                        self.status[name] = {"state": "done", "elapsed": r.get("elapsed", 0), "from": "studio-cache"}
        except Exception:
            pass

    def _save_cache(self, name):
        try:
            p = Path(STUDIO_CACHE)
            d = json.loads(p.read_text()) if p.exists() else {}
            d[self._key(name)] = self.results[name]
            p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    # ---- replay -----------------------------------------------------------
    def start(self):
        if self.pending:
            threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self):
        for name in self.pending:
            with self.lock:
                self.status[name] = {"state": "running", "started": time.time()}
            try:
                kw = dict(spec=self.spec, enable_accel_engines=False, risk_pct=self.risk,
                          min_h1_atr=self.min_h1_atr, initial_capital_usd=self.capital)
                knobs = cor.VARIANTS[name]
                factory = (lambda: cor.LabChampions(**kw, **knobs)) if knobs else (lambda: cor.ChampionsPaperEngine(**kw))
                t0 = time.time()
                res = cor.replay(self.bars, self.spreads, engine_factory=factory, commission_per_lot=self.commission)
                el = round(time.time() - t0, 1)
                with self.lock:
                    self.results[name] = {"summary": res.summary, "trades": res.trades, "elapsed": el}
                    self.status[name] = {"state": "done", "elapsed": el}
                self._save_cache(name)
            except Exception as e:  # noqa: BLE001
                with self.lock:
                    self.status[name] = {"state": "error", "error": str(e)}

    # ---- الگوریتم «اپ آفلاین»: موج و شلیک --------------------------------
    def _wave_bars_list(self):
        if self._wave_bars is None:
            self._wave_bars = [{"ts": float(b[0]), "o": float(b[1]), "h": float(b[2]),
                                "l": float(b[3]), "c": float(b[4]),
                                "v": float(b[5]) if len(b) > 5 else 0.0}
                               for b in self.bars]
        return self._wave_bars

    def _wave_min_move(self):
        if self._wave_floor is None:
            wb = self._wave_bars_list()
            self._wave_floor = (W.suggest_floor(wb, 60.0, 4.0, 10.0)
                                if len(wb) > 200 else 0.0)
        return self._wave_floor

    def waves_payload(self):
        if "waves" not in self._wave_cache:
            wb = self._wave_bars_list()
            floor = self._wave_min_move()
            r = W.find_waves(wb, mult=4.0, window=60.0,
                             max_dur=W.DEFAULT_MAX_DUR, min_move=floor)
            self._wave_cache["waves"] = {
                "algo": W.SCRIPT_VERSION,
                "typical": r["typical"], "threshold": r["threshold"],
                "min_move": floor,
                "wave_count": len(r["waves"]), "trend_count": len(r["trends"]),
                "days": r["days"]}
        return self._wave_cache["waves"]

    def ignitions_payload(self):
        if "ignitions" not in self._wave_cache:
            wb = self._wave_bars_list()
            floor = self._wave_min_move()
            d = W.detect_ignition(wb, 4.0, 60.0, floor)
            self._wave_cache["ignitions"] = {"algo": W.SCRIPT_VERSION,
                                             "spots": d["spots"]}
        return self._wave_cache["ignitions"]

    # ---- API payloads -----------------------------------------------------
    def meta(self):
        with self.lock:
            status = dict(self.status)
        return {"symbol": self.symbol, "source": self.source, "bars": len(self.bars),
                "range": self.range, "variants": self.variants, "status": status,
                "capital": self.capital, "risk": self.risk, "default_tf": self.default_tf,
                "timeframes": list(TF_SECONDS),
                "wave_algo": W.SCRIPT_VERSION}

    def trades_payload(self, name):
        with self.lock:
            r = self.results.get(name)
            st = self.status.get(name, {})
        if not r:
            return {"variant": name, "ready": False, "status": st}
        trs = []
        for t in r["trades"]:
            trs.append({"id": t.get("trade_id"), "engine": t.get("engine"), "side": t.get("side"),
                        "entry": t.get("entry"), "exit": t.get("exit"),
                        "opened_at": t.get("opened_at"), "closed_at": t.get("closed_at"),
                        "legs": t.get("legs_count", 1), "volume": t.get("volume"),
                        "net": t.get("net_after_cost_usd"), "r": t.get("r_multiple"),
                        "reason": t.get("exit_reason"), "mfe_r": t.get("mfe_r"), "mae_r": t.get("mae_r"),
                        "risk_usd": t.get("initial_risk_usd"), "stop_dist": t.get("initial_stop_dist_price")})
        return {"variant": name, "ready": True, "status": st, "summary": r["summary"],
                "monthly": monthly_breakdown(r["trades"]), "trades": trs}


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
.grid{display:grid;grid-template-columns:1.2fr .8fr;gap:12px;padding:12px 16px}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px}
.panel h2{font-size:13px;margin:0 0 8px;color:var(--sub);font-weight:600}
table{width:100%;border-collapse:collapse;font-family:var(--mono);font-size:12px}
th,td{padding:4px 6px;text-align:right;border-bottom:1px solid var(--line);white-space:nowrap}
th{color:var(--sub);font-weight:500}td:first-child,th:first-child{text-align:left}
#tradeList{max-height:340px;overflow:auto}
tr.trade{cursor:pointer}tr.trade:hover{background:rgba(59,130,246,.12)}tr.trade.sel{background:rgba(59,130,246,.22)}
#report{font-family:var(--mono);font-size:12px;white-space:pre-wrap;max-height:340px;overflow:auto;color:var(--text)}
.monthly{margin:0 16px 16px}
tr.zero td{color:#fb923c}
.wavewrap{margin:0 16px 16px}
.wavewrap .list{max-height:300px;overflow:auto}
@media(max-width:900px){.grid{grid-template-columns:1fr}}
</style></head>
<body>
<header>
  <h1>📈 Champions Replay Studio</h1>
  <span class="badge" id="meta">loading…</span>
  <span style="flex:1"></span>
  <label class="badge">variant <select id="variant"></select></label>
  <label class="badge">timeframe <select id="tf"></select></label>
  <label class="badge"><input type="checkbox" id="showIgn"> waves (offline algo)</label>
  <span class="badge" id="wavebuild" style="color:#38bdf8"></span>
  <button id="resetZoom">Reset zoom</button>
</header>
<div class="cards" id="cards"></div>
<div id="chartWrap">
  <div id="toolbar"><button id="zoomIn">＋</button><button id="zoomOut">－</button></div>
  <canvas id="chart"></canvas>
  <div id="readout"></div>
  <div id="hint">drag = pan · wheel = zoom · click a trade dot or a row = inspect</div>
</div>
<div class="grid">
  <div class="panel"><h2>Trades <span id="tradeCount" class="badge"></span></h2><div id="tradeList"></div></div>
  <div class="panel"><h2>Trade report</h2><div id="report">Click a trade (row or chart dot) to see entry → exit, legs, R, MFE/MAE and exit reason.</div></div>
</div>
<div class="panel monthly"><h2>Monthly breakdown</h2><div id="monthly"></div></div>
<div class="panel wavewrap"><h2>Waves day-by-day — offline algorithm (wave_studio) <span id="wcount" class="badge"></span></h2>
  <div class="list"><table id="waveDays"><thead><tr><th>day</th><th>bars</th><th>waves</th><th>ign</th><th>up/dn</th><th>biggest</th><th>total</th></tr></thead><tbody></tbody></table></div></div>
<script>
let META=null, CANDLES=[], TF=null, VARIANT=null, TRADES=[], SUMMARY=null, MONTHLY=[], IGN=[], WAVES=null;
let view={start:0,count:220}, hover=null, selected=null, dpr=window.devicePixelRatio||1;
const cv=document.getElementById('chart'), ctx=cv.getContext('2d');
const $=id=>document.getElementById(id);
function fmt$(x){if(x==null)return '–';const s=x<0?'−':'+';return s+'$'+Math.abs(x).toFixed(2);}
function cls(x){return x>0?'pos':(x<0?'neg':'');}
function tsStr(ts,full){const d=new Date(ts*1000);const p=n=>String(n).padStart(2,'0');
  return full?d.getUTCFullYear()+'-'+p(d.getUTCMonth()+1)+'-'+p(d.getUTCDate())+' '+p(d.getUTCHours())+':'+p(d.getUTCMinutes())
             :p(d.getUTCMonth()+1)+'-'+p(d.getUTCDate())+' '+p(d.getUTCHours())+':'+p(d.getUTCMinutes());}
async function j(url){const r=await fetch(url);return r.json();}
function lowerBound(arr,ts){let lo=0,hi=arr.length;while(lo<hi){const m=(lo+hi)>>1;if(arr[m][0]<ts)lo=m+1;else hi=m;}return lo;}
function idxForTime(ts){if(!CANDLES.length)return 0;const i=lowerBound(CANDLES,ts);return Math.min(i,CANDLES.length-1);}

async function loadMeta(){META=await j('/api/meta');
  $('meta').textContent=`${META.symbol} · ${META.source} · ${META.bars.toLocaleString()} M1 bars · ${tsStr(META.range[0],true)} → ${tsStr(META.range[1],true)} UTC`;
  const vs=$('variant');vs.innerHTML='';META.variants.forEach(v=>{const o=document.createElement('option');o.value=v;o.textContent=v;vs.appendChild(o);});
  VARIANT=META.variants[0];vs.value=VARIANT;
  const ts=$('tf');ts.innerHTML='';META.timeframes.forEach(t=>{const o=document.createElement('option');o.value=t;o.textContent=t;ts.appendChild(o);});
  TF=META.default_tf;ts.value=TF;
  if(META.wave_algo)$('wavebuild').textContent='waves algo '+META.wave_algo;
  await loadWaves();
  await loadCandles(); await loadTrades(); poll();
}
async function loadWaves(){try{const [w,ig]=await Promise.all([j('/api/waves'),j('/api/ignitions')]);
  WAVES=w;IGN=ig.spots||[];renderWaveDays();}catch(e){$('wavebuild').textContent='waves: error';}}
function renderWaveDays(){const tb=$('waveDays').querySelector('tbody');const d=WAVES&&WAVES.days||[];
  $('wcount').textContent=`(${d.length} days · ${WAVES?WAVES.wave_count:0} waves · ${IGN.length} ignitions · threshold ${WAVES?WAVES.threshold:'–'}$)`;
  const iso=ts=>new Date(ts*1000).toISOString().slice(0,10);
  const ignByDay={};IGN.forEach(s=>{const k=iso(s.ts);ignByDay[k]=(ignByDay[k]||0)+1;});
  let h='';d.forEach(r=>{h+=`<tr class="${r.waves?'':'zero'}"><td>${r.date}</td><td>${r.bars}</td><td>${r.waves}</td><td>${ignByDay[r.date]||0}</td><td>${r.up}/${r.down}</td><td>${r.biggest.toFixed(2)}</td><td>${r.total_move.toFixed(1)}</td></tr>`;});
  tb.innerHTML=h;}
async function loadCandles(){const d=await j('/api/candles?tf='+TF);CANDLES=d.candles;
  view.count=Math.min(220,CANDLES.length);view.start=Math.max(0,CANDLES.length-view.count);draw();}
async function loadTrades(){const d=await j('/api/trades?variant='+VARIANT);
  if(d.ready){TRADES=d.trades;SUMMARY=d.summary;MONTHLY=d.monthly;}else{TRADES=[];SUMMARY=null;MONTHLY=[];}
  renderCards();renderTrades();renderMonthly();draw();}
let pollTimer=null;
async function poll(){const m=await j('/api/meta');META.status=m.status;
  const running=Object.values(m.status).some(s=>s.state==='running'||s.state==='queued');
  const cur=m.status[VARIANT];
  if(cur&&cur.state==='done'&&(!SUMMARY)){await loadTrades();}
  renderCards();
  if(running){pollTimer=setTimeout(poll,2000);}else if(pollTimer){clearTimeout(pollTimer);pollTimer=null;}}

function renderCards(){const c=$('cards');const st=META.status[VARIANT]||{};
  if(!SUMMARY){c.innerHTML=`<div class="card"><div class="k">status</div><div class="v" style="font-size:13px">${st.state||'…'}${st.state==='running'?' ⏳':''}</div></div>`;return;}
  const s=SUMMARY;const items=[['net',fmt$(s.net_after_cost_usd),cls(s.net_after_cost_usd)],['PF',s.pf??'–',''],['max DD','$'+(s.max_dd_usd_after??0).toFixed(0),'neg'],
    ['trades',s.trades??0,''],['win %',(s.win_rate_pct??0).toFixed(1),''],['exp R',(s.expectancy_r??0).toFixed(3),cls(s.expectancy_r)]];
  c.innerHTML=items.map(([k,v,cl])=>`<div class="card"><div class="k">${k}</div><div class="v ${cl}">${v}</div></div>`).join('');}

function renderTrades(){const el=$('tradeList');$('tradeCount').textContent=TRADES.length?`(${TRADES.length})`:'';
  if(!TRADES.length){el.innerHTML='<div class="badge">Replay running… trades appear when ready.</div>';return;}
  let h='<table><thead><tr><th>#</th><th>engine</th><th>side</th><th>entry→exit</th><th>legs</th><th>net</th><th>R</th></tr></thead><tbody>';
  TRADES.forEach((t,i)=>{const eng=(t.engine||'').startsWith('M5')?'M5':'H1';
    h+=`<tr class="trade${selected===i?' sel':''}" data-i="${i}"><td>${i+1}</td><td>${eng}</td><td class="${t.side==='buy'?'pos':'neg'}">${t.side}</td><td>${tsStr(t.opened_at)}→${tsStr(t.closed_at)}</td><td>${t.legs>1?'×'+t.legs:'1'}</td><td class="${cls(t.net)}">${fmt$(t.net)}</td><td>${t.r==null?'–':t.r.toFixed(2)}</td></tr>`;});
  h+='</tbody></table>';el.innerHTML=h;
  el.querySelectorAll('tr.trade').forEach(r=>r.addEventListener('click',()=>selectTrade(+r.dataset.i,true)));}

function renderMonthly(){const el=$('monthly');if(!MONTHLY.length){el.innerHTML='';return;}
  let h='<table><thead><tr><th>month</th><th>n</th><th>net</th><th>win %</th><th>pyramided</th></tr></thead><tbody>';
  MONTHLY.forEach(m=>{h+=`<tr><td>${m.month}</td><td>${m.n}</td><td class="${cls(m.net)}">${fmt$(m.net)}</td><td>${m.wr}</td><td>${m.pyr}</td></tr>`;});
  el.innerHTML=h+'</tbody></table>';}

function selectTrade(i,jump){selected=i;const t=TRADES[i];if(!t)return;
  if(jump){const idx=idxForTime(t.opened_at);view.start=Math.max(0,Math.min(idx-Math.floor(view.count/2),CANDLES.length-view.count));}
  const eng=t.engine||'';const legs=t.legs>1?`  (${t.legs} legs, pyramided)`:'';
  $('report').textContent=
`Trade #${i+1}  [${eng}]  ${t.side.toUpperCase()}${legs}
Entry : ${t.entry}   @ ${tsStr(t.opened_at,true)} UTC
Exit  : ${t.exit}   @ ${tsStr(t.closed_at,true)} UTC
Volume: ${t.volume} lot   initial risk $${(t.risk_usd||0).toFixed(2)}   stop dist $${(t.stop_dist||0).toFixed(2)}
Net   : ${fmt$(t.net)}   R = ${t.r==null?'–':t.r.toFixed(3)}
MFE   : ${t.mfe_r==null?'–':t.mfe_r.toFixed(2)+' R'}   MAE: ${t.mae_r==null?'–':t.mae_r.toFixed(2)+' R'}
Exit reason: ${t.reason||'–'}`;
  renderTrades();draw();}

// ---- chart ------------------------------------------------------------
function resize(){const w=cv.clientWidth,h=cv.clientHeight;cv.width=w*dpr;cv.height=h*dpr;ctx.setTransform(dpr,0,0,dpr,0,0);draw();}
function draw(){const W=cv.clientWidth,H=cv.clientHeight;ctx.clearRect(0,0,W,H);
  if(!CANDLES.length)return;
  const padR=64,padB=22,padT=10,padL=8;const plotW=W-padR-padL,plotH=H-padB-padT;
  view.start=Math.max(0,Math.min(view.start,CANDLES.length-1));
  view.count=Math.max(20,Math.min(view.count,CANDLES.length));
  if(view.start+view.count>CANDLES.length)view.start=CANDLES.length-view.count;
  const s=view.start,n=view.count;const vis=CANDLES.slice(s,s+n);
  let lo=Infinity,hi=-Infinity;vis.forEach(c=>{lo=Math.min(lo,c[3]);hi=Math.max(hi,c[2]);});
  // include visible trade prices so markers stay in view
  TRADES.forEach(t=>{const ei=idxForTime(t.opened_at),xi=idxForTime(t.closed_at);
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
  TRADES.forEach((t,i)=>{const ei=idxForTime(t.opened_at),xi=idxForTime(t.closed_at);
    if(ei<s-2&&xi<s-2)return;if(ei>s+n+2&&xi>s+n+2)return;
    const ex=x(ei),ey=y(t.entry),xx=x(xi),xy=y(t.exit);const col=t.side==='buy'?'#10b981':'#f43f5e';
    ctx.save();ctx.strokeStyle=col;ctx.setLineDash([4,3]);ctx.lineWidth=selected===i?2:1.2;
    ctx.beginPath();ctx.moveTo(ex,ey);ctx.lineTo(xx,xy);ctx.stroke();ctx.setLineDash([]);
    ctx.fillStyle=col;ctx.beginPath();ctx.arc(ex,ey,selected===i?5:3.5,0,7);ctx.fill();
    ctx.beginPath();ctx.arc(xx,xy,selected===i?5:3.5,0,7);ctx.strokeStyle=col;ctx.lineWidth=1.5;ctx.stroke();
    if(t.legs>1){ctx.fillStyle='#fbbf24';ctx.font='10px monospace';ctx.fillText('×'+t.legs,ex+6,ey-6);}
    const mx=(ex+xx)/2,my=(ey+xy)/2;ctx.font='11px monospace';ctx.fillStyle=t.net>=0?'#10b981':'#f43f5e';
    ctx.fillText(fmt$(t.net),mx-20,my-6);ctx.restore();});
  // کندل‌های «شلیک» الگوریتم اپ آفلاین (wave_studio)
  if(document.getElementById('showIgn').checked){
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
// ---- interaction ------------------------------------------------------
let dragging=false,dragX=0,dragStart=0;
cv.addEventListener('mousedown',e=>{dragging=true;dragX=e.clientX;dragStart=view.start;});
window.addEventListener('mouseup',()=>dragging=false);
cv.addEventListener('mousemove',e=>{const r=cv.getBoundingClientRect();const mx=e.clientX-r.left,my=e.clientY-r.top;
  if(dragging){const plotW=cv.clientWidth-72;const per=plotW/view.count;view.start=dragStart-Math.round((e.clientX-dragX)/per);draw();}
  else{hover={mx,my};draw();}});
cv.addEventListener('mouseleave',()=>{hover=null;$('readout').textContent='';draw();});
cv.addEventListener('wheel',e=>{e.preventDefault();const r=cv.getBoundingClientRect();const mx=e.clientX-r.left;
  const plotW=cv.clientWidth-72;const frac=(mx-8)/plotW;const anchor=view.start+frac*view.count;
  const f=e.deltaY>0?1.2:1/1.2;view.count=Math.round(view.count*f);view.start=Math.round(anchor-frac*view.count);draw();},{passive:false});
cv.addEventListener('click',e=>{if(Math.abs(e.clientX-dragX)>4)return;const r=cv.getBoundingClientRect();const mx=e.clientX-r.left,my=e.clientY-r.top;
  const W=cv.clientWidth,padL=8,padR=64,plotW=W-padL-padR;const s=view.start,n=view.count;
  const x=i=>padL+(i-s+0.5)*plotW/n;
  // price scale recompute (match draw)
  const vis=CANDLES.slice(s,s+n);let lo=Infinity,hi=-Infinity;vis.forEach(c=>{lo=Math.min(lo,c[3]);hi=Math.max(hi,c[2]);});
  TRADES.forEach(t=>{const ei=idxForTime(t.opened_at),xi=idxForTime(t.closed_at);if((ei>=s-2&&ei<=s+n+2)||(xi>=s-2&&xi<=s+n+2)){lo=Math.min(lo,t.entry,t.exit);hi=Math.max(hi,t.entry,t.exit);}});
  const pad=(hi-lo)*0.08||1;lo-=pad;hi+=pad;const H=cv.clientHeight,padT=10,padB=22,plotH=H-padT-padB;const y=p=>padT+(hi-p)*plotH/(hi-lo);
  let best=-1,bd=14;TRADES.forEach((t,i)=>{const ei=idxForTime(t.opened_at),xi=idxForTime(t.closed_at);
    [[x(ei),y(t.entry)],[x(xi),y(t.exit)]].forEach(([px,py])=>{const d=Math.hypot(px-mx,py-my);if(d<bd){bd=d;best=i;}});});
  if(best>=0)selectTrade(best,false);});
$('variant').addEventListener('change',async e=>{VARIANT=e.target.value;selected=null;SUMMARY=null;await loadTrades();poll();});
$('tf').addEventListener('change',async e=>{TF=e.target.value;await loadCandles();});
$('resetZoom').addEventListener('click',()=>{view.count=Math.min(220,CANDLES.length);view.start=CANDLES.length-view.count;draw();});
$('zoomIn').addEventListener('click',()=>{view.count=Math.round(view.count/1.3);draw();});
$('zoomOut').addEventListener('click',()=>{view.count=Math.round(view.count*1.3);draw();});
$('showIgn').addEventListener('change',draw);
window.addEventListener('resize',resize);
loadMeta().then(resize);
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
            elif u.path == "/api/trades":
                name = (q.get("variant") or [studio.variants[0]])[0]
                self._send(200, json.dumps(studio.trades_payload(name)), "application/json")
            else:
                self._send(404, "not found", "text/plain")
    return H


def main():
    ap = argparse.ArgumentParser(description="Offline Champions Replay Studio (read-only, ORDERS=0)")
    ap.add_argument("--mt5-csv", help="MT5 M1 export CSV (a year of gold)")
    ap.add_argument("--logs-dir", help="folder with recorded s1_ticks_<SYMBOL>_*.jsonl")
    ap.add_argument("--symbol", default="XAUUSD_i")
    ap.add_argument("--variants", nargs="*", default=["pyramid_1r", "baseline"])
    ap.add_argument("--capital", type=float, default=1000.0)
    ap.add_argument("--risk-pct", type=float, default=1.5)
    ap.add_argument("--commission", type=float, default=7.0)
    ap.add_argument("--min-h1-atr", type=float, default=None)
    ap.add_argument("--spec", default=None)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8796)
    a = ap.parse_args()
    for v in a.variants:
        if v not in cor.VARIANTS and v != "baseline":
            raise SystemExit(f"unknown variant {v!r}; have {list(cor.VARIANTS)}")
    studio = Studio(a)
    studio.start()
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(studio))
    print(f"\n  Champions Replay Studio — {studio.symbol} · {studio.source}")
    print(f"  {len(studio.bars):,} M1 bars · variants {studio.variants}")
    print(f"  Open:  http://127.0.0.1:{a.port}   (read-only, ORDERS=0)")
    print(f"  Chart shows now; trades stream in as the replay finishes (cached after).\n", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped.")


if __name__ == "__main__":
    main()
