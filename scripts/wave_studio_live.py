#!/usr/bin/env python3
"""🌊 استودیوی موج — اپ آفلاین (wave_studio) روی چارت کندلی.

دقیقاً همان الگوریتمِ اپ آفلاین («موج» زیگزاگ + «شلیک» کندل ناگهانی +
جدول روزبه‌روز) روی داده‌ی اکسپورت MT5 خودت؛ فقط خواندنی است.
هیچ انجین معاملاتی‌ای اجرا نمی‌شود — نه Champions و نه چیز دیگر. ORDERS=0.

    python3 scripts/wave_studio_live.py --mt5-csv "/path/xauusd_m1_year.csv" --symbol XAUUSD_i --port 8798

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
import wave_studio as W  # noqa: E402  الگوریتم موج از همان منبعِ اپ آفلاین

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


class Studio:
    def __init__(self, a):
        self.a = a
        self.symbol = a.symbol
        self.lock = threading.Lock()
        self._load_data()
        self.candles = {tf: aggregate(self.bars, sec) for tf, sec in TF_SECONDS.items()}
        self.default_tf = "M15" if len(self.bars) > 60000 else "M5"
        self.t0 = time.time()
        # داده‌ی موج: کندل‌ها به شکل دیکشنری که wave_studio می‌فهمد
        self._wave_bars = None
        self._wave_floor = None
        self._wave_cache = {}

    def _load_data(self):
        a = self.a
        p = Path(a.mt5_csv).expanduser()
        if not p.exists():
            raise SystemExit(f"CSV not found: {p}")
        wb, note, stats = W.load_csv(p)
        if not wb:
            raise SystemExit(f"CSV not readable: {note}")
        self._dict_bars = wb
        self.bars = [[int(b["ts"]), b["o"], b["h"], b["l"], b["c"], b.get("v", 0.0)] for b in wb]
        self.source = f"MT5 CSV: {p.name}"
        self.range = [int(self.bars[0][0]), int(self.bars[-1][0])]

    # ---- الگوریتم «اپ آفلاین»: موج و شلیک --------------------------------
    def _wave_bars_list(self):
        if self._wave_bars is None:
            self._wave_bars = self._dict_bars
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
        return {"symbol": self.symbol, "source": self.source, "bars": len(self.bars),
                "range": self.range, "timeframes": list(TF_SECONDS),
                "default_tf": self.default_tf,
                "wave_algo": W.SCRIPT_VERSION}


HTML = r"""<!DOCTYPE html>
<html lang="fa"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>استودیوی موج</title>
<style>
:root{--bg:#0b1220;--panel:#101a2e;--line:rgba(148,163,184,.18);--text:#dbe6fb;--sub:#8ea3c4;--green:#10b981;--red:#f43f5e;--accent:#3b82f6;--mono:ui-monospace,Menlo,Consolas,monospace}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,Segoe UI,Roboto,sans-serif}
header{display:flex;flex-wrap:wrap;gap:10px;align-items:center;padding:12px 16px;border-bottom:1px solid var(--line);background:var(--panel)}
header h1{font-size:16px;margin:0 14px 0 0}
.badge{font-size:12px;color:var(--sub)}
select,button{background:#0b1220;color:var(--text);border:1px solid var(--line);border-radius:8px;padding:6px 10px;font-size:13px;cursor:pointer}
button:hover,select:hover{border-color:var(--accent)}
#chartWrap{position:relative;margin:12px 16px;border:1px solid var(--line);border-radius:10px;background:#0a0f1c;overflow:hidden}
#chart{display:block;width:100%;height:62vh;cursor:crosshair}
#toolbar{position:absolute;top:8px;left:8px;display:flex;gap:6px;z-index:5}
#readout{position:absolute;top:8px;right:8px;font-family:var(--mono);font-size:12px;color:var(--sub);background:rgba(11,18,32,.8);padding:4px 8px;border-radius:6px;z-index:5;pointer-events:none}
#hint{position:absolute;bottom:6px;left:8px;font-size:11px;color:var(--sub);z-index:5;pointer-events:none}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px}
.panel h2{font-size:13px;margin:0 0 8px;color:var(--sub);font-weight:600}
table{width:100%;border-collapse:collapse;font-family:var(--mono);font-size:12px}
th,td{padding:4px 6px;text-align:right;border-bottom:1px solid var(--line);white-space:nowrap}
th{color:var(--sub);font-weight:500}td:first-child,th:first-child{text-align:left}
tr.zero td{color:#fb923c}
.wavewrap{margin:0 16px 16px}
.wavewrap .list{max-height:300px;overflow:auto}
.pos{color:var(--green)}.neg{color:var(--red)}
</style></head>
<body>
<header>
  <h1>🌊 استودیوی موج</h1>
  <span class="badge" id="meta">loading…</span>
  <span style="flex:1"></span>
  <label class="badge">timeframe <select id="tf"></select></label>
  <label class="badge"><input type="checkbox" id="showIgn" checked> موج / شلیک</label>
  <span class="badge" id="wavebuild" style="color:#38bdf8"></span>
  <button id="resetZoom">Reset zoom</button>
</header>
<div id="chartWrap">
  <div id="toolbar"><button id="zoomIn">＋</button><button id="zoomOut">－</button></div>
  <canvas id="chart"></canvas>
  <div id="readout"></div>
  <div id="hint">drag = pan · wheel = zoom</div>
</div>
<div class="panel wavewrap"><h2>موج‌ها روز به روز — الگوریتم اپ آفلاین (wave_studio) <span id="wcount" class="badge"></span></h2>
  <div class="list"><table id="waveDays"><thead><tr><th>day</th><th>bars</th><th>waves</th><th>ign</th><th>up/dn</th><th>biggest</th><th>total</th></tr></thead><tbody></tbody></table></div></div>
<script>
let META=null, CANDLES=[], TF=null, IGN=[], WAVES=null;
let view={start:0,count:220}, hover=null, dpr=window.devicePixelRatio||1;
const cv=document.getElementById('chart'), ctx=cv.getContext('2d');
const $=id=>document.getElementById(id);
function tsStr(ts,full){const d=new Date(ts*1000);const p=n=>String(n).padStart(2,'0');
  return full?d.getUTCFullYear()+'-'+p(d.getUTCMonth()+1)+'-'+p(d.getUTCDate())+' '+p(d.getUTCHours())+':'+p(d.getUTCMinutes())
             :p(d.getUTCMonth()+1)+'-'+p(d.getUTCDate())+' '+p(d.getUTCHours())+':'+p(d.getUTCMinutes());}
async function j(url){const r=await fetch(url);return r.json();}
function lowerBound(arr,ts){let lo=0,hi=arr.length;while(lo<hi){const m=(lo+hi)>>1;if(arr[m][0]<ts)lo=m+1;else hi=m;}return lo;}
function idxForTime(ts){if(!CANDLES.length)return 0;const i=lowerBound(CANDLES,ts);return Math.min(i,CANDLES.length-1);}

async function loadMeta(){META=await j('/api/meta');
  $('meta').textContent=`${META.symbol} · ${META.source} · ${META.bars.toLocaleString()} M1 bars · ${tsStr(META.range[0],true)} → ${tsStr(META.range[1],true)} UTC`;
  const ts=$('tf');ts.innerHTML='';META.timeframes.forEach(t=>{const o=document.createElement('option');o.value=t;o.textContent=t;ts.appendChild(o);});
  TF=META.default_tf;ts.value=TF;
  if(META.wave_algo)$('wavebuild').textContent='waves algo '+META.wave_algo;
  await loadWaves();
  await loadCandles();
}
async function loadWaves(){try{const [w,ig]=await Promise.all([j('/api/waves'),j('/api/ignitions')]);
  WAVES=w;IGN=ig.spots||[];renderWaveDays();draw();}catch(e){$('wavebuild').textContent='waves: error';}}
function renderWaveDays(){const tb=$('waveDays').querySelector('tbody');const d=WAVES&&WAVES.days||[];
  $('wcount').textContent=`(${d.length} روز · ${WAVES?WAVES.wave_count:0} موج · ${IGN.length} شلیک · آستانه ${WAVES?WAVES.threshold:'–'}$)`;
  const iso=ts=>new Date(ts*1000).toISOString().slice(0,10);
  const ignByDay={};IGN.forEach(s=>{const k=iso(s.ts);ignByDay[k]=(ignByDay[k]||0)+1;});
  let h='';d.forEach(r=>{h+=`<tr class="${r.waves?'':'zero'}"><td>${r.date}</td><td>${r.bars}</td><td>${r.waves}</td><td>${ignByDay[r.date]||0}</td><td>${r.up}/${r.down}</td><td>${r.biggest.toFixed(2)}</td><td>${r.total_move.toFixed(1)}</td></tr>`;});
  tb.innerHTML=h;}
async function loadCandles(){const d=await j('/api/candles?tf='+TF);CANDLES=d.candles;
  view.count=Math.min(220,CANDLES.length);view.start=Math.max(0,CANDLES.length-view.count);draw();}

function resize(){const w=cv.clientWidth,h=cv.clientHeight;cv.width=w*dpr;cv.height=h*dpr;ctx.setTransform(dpr,0,0,dpr,0,0);draw();}
function draw(){const W=cv.clientWidth,H=cv.clientHeight;ctx.clearRect(0,0,W,H);
  if(!CANDLES.length)return;
  const padR=64,padB=22,padT=10,padL=8;const plotW=W-padR-padL,plotH=H-padB-padT;
  view.start=Math.max(0,Math.min(view.start,CANDLES.length-1));
  view.count=Math.max(20,Math.min(view.count,CANDLES.length));
  if(view.start+view.count>CANDLES.length)view.start=CANDLES.length-view.count;
  const s=view.start,n=view.count;const vis=CANDLES.slice(s,s+n);
  let lo=Infinity,hi=-Infinity;vis.forEach(c=>{lo=Math.min(lo,c[3]);hi=Math.max(hi,c[2]);});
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
  // کندل‌های «شلیک» — همان کندلی که از آستانه رد شد (نه بعد از برگشت)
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
            else:
                self._send(404, json.dumps({"error": "not found"}), "application/json")

    return H


def main():
    ap = argparse.ArgumentParser(description="🌊 استودیوی موج — wave_studio offline algorithm on your MT5 export (read-only, ORDERS=0)")
    ap.add_argument("--mt5-csv", "--csv", dest="mt5_csv", required=True, help="path to your MT5 CSV export (M1)")
    ap.add_argument("--symbol", default="XAUUSD_i")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8798)
    a = ap.parse_args()
    studio = Studio(a)
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(studio))
    print(f"\n  🌊 استودیوی موج — {studio.symbol} · {studio.source}")
    print(f"  {len(studio.bars):,} کندل · الگوریتم موج {W.SCRIPT_VERSION}")
    print(f"  باز کن:  http://127.0.0.1:{a.port}   (read-only، ORDERS=0)\n", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped.")


if __name__ == "__main__":
    main()
