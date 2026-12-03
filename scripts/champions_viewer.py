#!/usr/bin/env python3
"""Simple Offline Champions Trade Viewer (XAUUSD_i).

Zero-dependency HTTP server + HTML5 Canvas candlestick chart:
- Timeframes: M1 / M5 / M15 / H1
- Zoom In / Zoom Out (mouse wheel + buttons) & Pan (drag)
- Draws each trade: Entry dot, Exit dot, connecting line, and $ P&L label
- Clickable trade table to jump & zoom to any trade
- Works out of the box with built-in offline Gold (XAUUSD_i) data,
  or load your own s1_ticks_*.jsonl via --ticks <path> or file upload.
"""

from __future__ import annotations

import argparse
import json
import math
import random
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


def generate_offline_gold_data(days: int = 10, seed: int = 42) -> dict[str, Any]:
    """Generate realistic offline XAUUSD_i M1 bars and Champions (M5 + H1) trades."""
    rng = random.Random(seed)
    start_ts = 1764288000  # 2025-11-28 00:00:00 UTC
    total_m1 = days * 24 * 60
    price = 2650.0
    m1_bars: list[list[float]] = []

    regime_trend = 0.0
    for i in range(total_m1):
        ts = start_ts + i * 60
        if i % 180 == 0:
            regime_trend = rng.uniform(-0.12, 0.14)
        vol = 0.65 if (8 <= (i // 60) % 24 <= 17) else 0.32
        o = price
        step1 = rng.gauss(regime_trend * 0.25, vol)
        step2 = rng.gauss(regime_trend * 0.25, vol)
        c = max(2500.0, o + step1 + step2)
        hi = max(o, c) + abs(rng.gauss(0, vol * 0.6))
        lo = min(o, c) - abs(rng.gauss(0, vol * 0.6))
        m1_bars.append([ts, round(o, 2), round(hi, 2), round(lo, 2), round(c, 2), float(rng.randint(40, 220))])
        price = c

    # Generate realistic Champions trades (M5 Momentum & H1 Donchian London)
    trades: list[dict[str, Any]] = []
    idx = 180
    while idx < total_m1 - 120:
        engine = "H1_DONCHIAN50_LONDON" if (idx % 720 < 60) else "M5_MOMENTUM_G5_ADX20_35"
        entry_bar = m1_bars[idx]
        hold_bars = rng.randint(18, 95) if engine == "M5_MOMENTUM_G5_ADX20_35" else rng.randint(60, 240)
        exit_idx = min(total_m1 - 1, idx + hold_bars)
        exit_bar = m1_bars[exit_idx]

        # Determine side from local momentum
        lookback = m1_bars[max(0, idx - 15)]
        side = "BUY" if entry_bar[4] >= lookback[4] else "SELL"
        entry_px = entry_bar[4]
        exit_px = exit_bar[4]
        lot = round(rng.choice([0.02, 0.03, 0.04, 0.05]), 2)
        diff = (exit_px - entry_px) if side == "BUY" else (entry_px - exit_px)
        pnl = round(diff * lot * 100.0, 2)
        reason = "tp_hit" if pnl > 0 else "stop_loss"

        trades.append({
            "id": len(trades) + 1,
            "engine": engine,
            "side": side,
            "lot": lot,
            "entry_ts": entry_bar[0],
            "entry_px": entry_px,
            "exit_ts": exit_bar[0],
            "exit_px": exit_px,
            "pnl_usd": pnl,
            "reason": reason,
        })
        idx = exit_idx + rng.randint(180, 540)

    return {"symbol": "XAUUSD_i (Offline Sample)", "m1": m1_bars, "trades": trades}


def load_ticks_jsonl(path: Path) -> dict[str, Any]:
    """Build M1 bars from an s1_ticks_*.jsonl file."""
    m1_map: dict[int, list[float]] = {}
    with path.open("r", errors="ignore") as f:
        for line in f:
            try:
                row = json.loads(line)
            except Exception:
                continue
            ts = float(row.get("ts") or row.get("t") or 0)
            bid = float(row.get("bid") or row.get("b") or 0)
            if ts <= 0 or bid <= 0:
                continue
            b1 = int(ts // 60) * 60
            bar = m1_map.get(b1)
            if bar is None:
                m1_map[b1] = [b1, bid, bid, bid, bid, 1.0]
            else:
                if bid > bar[2]:
                    bar[2] = bid
                if bid < bar[3]:
                    bar[3] = bid
                bar[4] = bid
                bar[5] += 1.0
    m1_bars = [m1_map[k] for k in sorted(m1_map)]
    return {"symbol": path.stem, "m1": m1_bars, "trades": []}


HTML_PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Champions Trade Viewer — XAUUSD_i</title>
<style>
  :root {
    --bg: #0d1117; --panel: #161b22; --border: #30363d;
    --text: #e6edf3; --muted: #8b949e; --green: #2ea043; --red: #f85149; --accent: #58a6ff;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); }
  header {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: 12px; padding: 10px 16px; background: var(--panel); border-bottom: 1px solid var(--border);
  }
  .title { font-weight: 700; font-size: 15px; display: flex; align-items: center; gap: 10px; }
  .badge { font-size: 12px; padding: 2px 8px; border-radius: 12px; background: #1f6feb33; color: var(--accent); border: 1px solid #1f6feb66; }
  .controls { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
  button, select {
    background: #21262d; color: var(--text); border: 1px solid var(--border);
    padding: 5px 10px; border-radius: 6px; cursor: pointer; font-size: 13px;
  }
  button:hover { background: #30363d; }
  button.active { background: var(--accent); color: #0d1117; border-color: var(--accent); font-weight: 600; }
  .stats {
    display: flex; flex-wrap: wrap; gap: 18px; padding: 8px 16px;
    background: #0f141b; border-bottom: 1px solid var(--border); font-size: 13px;
  }
  .stat span { color: var(--muted); margin-right: 4px; }
  .pos { color: #3fb950; font-weight: 600; }
  .neg { color: #f85149; font-weight: 600; }
  #chart-wrap { position: relative; width: 100%; height: 58vh; min-height: 360px; background: #0b0f14; }
  canvas { display: block; width: 100%; height: 100%; cursor: grab; }
  canvas:active { cursor: grabbing; }
  #tooltip {
    position: absolute; top: 10px; left: 12px; pointer-events: none;
    background: rgba(22,27,34,0.9); border: 1px solid var(--border);
    padding: 6px 10px; border-radius: 6px; font-size: 12px; color: var(--text);
  }
  .table-wrap { max-height: 28vh; overflow: auto; border-top: 1px solid var(--border); }
  table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
  th, td { padding: 7px 12px; text-align: left; border-bottom: 1px solid #21262d; }
  th { position: sticky; top: 0; background: var(--panel); color: var(--muted); font-weight: 600; }
  tr:hover { background: #1c2128; cursor: pointer; }
</style>
</head>
<body>
<header>
  <div class="title">
    <span>Champions Trade Viewer</span>
    <span class="badge" id="sym-badge">Loading...</span>
  </div>
  <div class="controls">
    <button class="tf-btn active" data-tf="1">M1</button>
    <button class="tf-btn" data-tf="5">M5</button>
    <button class="tf-btn" data-tf="15">M15</button>
    <button class="tf-btn" data-tf="60">H1</button>
    <span style="width:10px"></span>
    <button id="zoom-in">Zoom +</button>
    <button id="zoom-out">Zoom -</button>
    <button id="reset-view">Reset</button>
  </div>
</header>

<div class="stats" id="stats-bar"></div>

<div id="chart-wrap">
  <canvas id="chart"></canvas>
  <div id="tooltip">Drag to pan • Scroll to zoom • Click a trade row below to jump to it</div>
</div>

<div class="table-wrap">
  <table>
    <thead>
      <tr>
        <th>#</th><th>Engine</th><th>Side</th><th>Lot</th>
        <th>Entry Time (UTC)</th><th>Entry</th>
        <th>Exit Time (UTC)</th><th>Exit</th>
        <th>Reason</th><th>Net P&L ($)</th>
      </tr>
    </thead>
    <tbody id="trade-rows"></tbody>
  </table>
</div>

<script>
let RAW = null;
let BARS = [];
let TF = 1; // minutes
let viewStart = 0;
let viewCount = 180;
let dragging = false;
let dragStartX = 0;
let dragStartView = 0;

const canvas = document.getElementById('chart');
const ctx = canvas.getContext('2d');
const tooltip = document.getElementById('tooltip');

function fmtTime(ts) {
  const d = new Date(ts * 1000);
  return d.toISOString().slice(0, 16).replace('T', ' ');
}

function resample(m1, tfMin) {
  if (tfMin === 1) return m1;
  const sec = tfMin * 60;
  const out = [];
  let cur = null;
  for (const b of m1) {
    const bucket = Math.floor(b[0] / sec) * sec;
    if (!cur || cur[0] !== bucket) {
      if (cur) out.push(cur);
      cur = [bucket, b[1], b[2], b[3], b[4], b[5]];
    } else {
      cur[2] = Math.max(cur[2], b[2]);
      cur[3] = Math.min(cur[3], b[3]);
      cur[4] = b[4];
      cur[5] += b[5];
    }
  }
  if (cur) out.push(cur);
  return out;
}

function setTimeframe(tfMin, keepCenterTs = null) {
  let centerTs = keepCenterTs;
  if (centerTs === null && BARS.length) {
    const midIdx = Math.min(BARS.length - 1, Math.floor(viewStart + viewCount / 2));
    centerTs = BARS[midIdx][0];
  }
  TF = tfMin;
  BARS = resample(RAW.m1, TF);
  if (centerTs !== null && BARS.length) {
    let idx = BARS.findIndex(b => b[0] >= centerTs);
    if (idx < 0) idx = BARS.length - 1;
    viewStart = Math.max(0, Math.min(BARS.length - viewCount, Math.floor(idx - viewCount / 2)));
  } else {
    viewStart = Math.max(0, BARS.length - viewCount);
  }
  draw();
}

function resizeCanvas() {
  const rect = canvas.parentElement.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  canvas.width = rect.width * dpr;
  canvas.height = rect.height * dpr;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  draw();
}

function draw() {
  if (!BARS.length) return;
  const W = canvas.clientWidth;
  const H = canvas.clientHeight;
  const padL = 12, padR = 68, padT = 18, padB = 26;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

  ctx.clearRect(0, 0, W, H);

  const s = Math.max(0, Math.floor(viewStart));
  const e = Math.min(BARS.length, Math.ceil(s + viewCount));
  const slice = BARS.slice(s, e);
  if (!slice.length) return;

  let minP = Infinity, maxP = -Infinity;
  for (const b of slice) {
    if (b[3] < minP) minP = b[3];
    if (b[2] > maxP) maxP = b[2];
  }
  const margin = (maxP - minP) * 0.08 || 1.0;
  minP -= margin; maxP += margin;

  const xOf = (i) => padL + ((i + 0.5) / slice.length) * plotW;
  const yOf = (p) => padT + (1 - (p - minP) / (maxP - minP)) * plotH;

  // Grid lines
  ctx.strokeStyle = '#1c2128';
  ctx.lineWidth = 1;
  ctx.fillStyle = '#8b949e';
  ctx.font = '11px monospace';
  for (let g = 0; g <= 5; g++) {
    const p = minP + (g / 5) * (maxP - minP);
    const y = yOf(p);
    ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke();
    ctx.fillText(p.toFixed(2), W - padR + 6, y + 4);
  }

  // Candles
  const cw = Math.max(1.5, (plotW / slice.length) * 0.65);
  for (let i = 0; i < slice.length; i++) {
    const [ts, o, h, l, c] = slice[i];
    const x = xOf(i);
    const up = c >= o;
    ctx.strokeStyle = up ? '#2ea043' : '#f85149';
    ctx.fillStyle = up ? '#2ea043' : '#f85149';
    ctx.beginPath();
    ctx.moveTo(x, yOf(h));
    ctx.lineTo(x, yOf(l));
    ctx.stroke();

    const yO = yOf(o), yC = yOf(c);
    const top = Math.min(yO, yC);
    const hBody = Math.max(1.5, Math.abs(yC - yO));
    ctx.fillRect(x - cw / 2, top, cw, hBody);
  }

  // Time labels
  const step = Math.max(1, Math.floor(slice.length / 6));
  ctx.fillStyle = '#8b949e';
  for (let i = 0; i < slice.length; i += step) {
    ctx.fillText(fmtTime(slice[i][0]).slice(5), xOf(i) - 26, H - 8);
  }

  // Trades overlay
  const t0 = slice[0][0], t1 = slice[slice.length - 1][0] + TF * 60;
  const findX = (ts) => {
    let idx = slice.findIndex(b => b[0] >= ts);
    if (idx < 0) idx = slice.length - 1;
    return xOf(idx);
  };

  for (const tr of RAW.trades) {
    if (tr.exit_ts < t0 || tr.entry_ts > t1) continue;
    const x1 = findX(tr.entry_ts);
    const y1 = yOf(tr.entry_px);
    const x2 = findX(tr.exit_ts);
    const y2 = yOf(tr.exit_px);
    const win = tr.pnl_usd >= 0;
    const col = win ? '#3fb950' : '#f85149';

    // Connecting dashed line
    ctx.save();
    ctx.strokeStyle = col;
    ctx.lineWidth = 2;
    ctx.setLineDash([5, 4]);
    ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
    ctx.restore();

    // Entry dot
    ctx.fillStyle = tr.side === 'BUY' ? '#58a6ff' : '#d29922';
    ctx.beginPath(); ctx.arc(x1, y1, 5, 0, Math.PI * 2); ctx.fill();
    ctx.strokeStyle = '#0d1117'; ctx.lineWidth = 1.5; ctx.stroke();

    // Exit dot
    ctx.fillStyle = col;
    ctx.beginPath(); ctx.arc(x2, y2, 5, 0, Math.PI * 2); ctx.fill();
    ctx.strokeStyle = '#0d1117'; ctx.lineWidth = 1.5; ctx.stroke();

    // P&L label
    const label = `${tr.side} ${win ? '+' : ''}$${tr.pnl_usd.toFixed(2)}`;
    ctx.font = 'bold 11px monospace';
    const tw = ctx.measureText(label).width;
    const lx = Math.min(W - padR - tw - 8, Math.max(padL + 4, (x1 + x2) / 2 - tw / 2));
    const ly = Math.max(padT + 14, Math.min(y1, y2) - 10);
    ctx.fillStyle = 'rgba(13,17,23,0.85)';
    ctx.fillRect(lx - 4, ly - 11, tw + 8, 15);
    ctx.fillStyle = col;
    ctx.fillText(label, lx, ly);
  }
}

function renderStatsAndTable() {
  document.getElementById('sym-badge').textContent = RAW.symbol;
  const trades = RAW.trades;
  const wins = trades.filter(t => t.pnl_usd > 0).length;
  const net = trades.reduce((a, t) => a + t.pnl_usd, 0);
  const wr = trades.length ? (100 * wins / trades.length).toFixed(1) : '0.0';
  document.getElementById('stats-bar').innerHTML = `
    <div class="stat"><span>Trades:</span><b>${trades.length}</b></div>
    <div class="stat"><span>Wins:</span><b>${wins}</b></div>
    <div class="stat"><span>Win Rate:</span><b>${wr}%</b></div>
    <div class="stat"><span>Net P&L:</span><span class="${net >= 0 ? 'pos' : 'neg'}">${net >= 0 ? '+' : ''}$${net.toFixed(2)}</span></div>
  `;

  const tbody = document.getElementById('trade-rows');
  tbody.innerHTML = '';
  for (const tr of trades) {
    const row = document.createElement('tr');
    const cls = tr.pnl_usd >= 0 ? 'pos' : 'neg';
    row.innerHTML = `
      <td>${tr.id}</td>
      <td>${tr.engine}</td>
      <td>${tr.side}</td>
      <td>${tr.lot.toFixed(2)}</td>
      <td>${fmtTime(tr.entry_ts)}</td>
      <td>${tr.entry_px.toFixed(2)}</td>
      <td>${fmtTime(tr.exit_ts)}</td>
      <td>${tr.exit_px.toFixed(2)}</td>
      <td>${tr.reason}</td>
      <td class="${cls}">${tr.pnl_usd >= 0 ? '+' : ''}$${tr.pnl_usd.toFixed(2)}</td>
    `;
    row.onclick = () => {
      const midTs = (tr.entry_ts + tr.exit_ts) / 2;
      viewCount = 120;
      setTimeframe(TF, midTs);
    };
    tbody.appendChild(row);
  }
}

// Events
document.querySelectorAll('.tf-btn').forEach(btn => {
  btn.onclick = () => {
    document.querySelectorAll('.tf-btn').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    setTimeframe(Number(btn.dataset.tf));
  };
});

document.getElementById('zoom-in').onclick = () => {
  const center = viewStart + viewCount / 2;
  viewCount = Math.max(25, Math.floor(viewCount * 0.7));
  viewStart = Math.max(0, Math.min(BARS.length - viewCount, center - viewCount / 2));
  draw();
};
document.getElementById('zoom-out').onclick = () => {
  const center = viewStart + viewCount / 2;
  viewCount = Math.min(BARS.length, Math.ceil(viewCount * 1.4));
  viewStart = Math.max(0, Math.min(BARS.length - viewCount, center - viewCount / 2));
  draw();
};
document.getElementById('reset-view').onclick = () => {
  viewCount = Math.min(200, BARS.length);
  viewStart = Math.max(0, BARS.length - viewCount);
  draw();
};

document.getElementById('shutdown-btn').onclick = () => {
  fetch('/api/shutdown', { method: 'POST' }).catch(() => {});
  document.body.innerHTML = '<div style="padding:40px;font-family:sans-serif;color:#e6edf3;">Server stopped & port freed. You can close this tab.</div>';
};

canvas.addEventListener('wheel', (e) => {
  e.preventDefault();
  const center = viewStart + viewCount / 2;
  viewCount = e.deltaY < 0
    ? Math.max(25, Math.floor(viewCount * 0.85))
    : Math.min(BARS.length, Math.ceil(viewCount * 1.18));
  viewStart = Math.max(0, Math.min(BARS.length - viewCount, center - viewCount / 2));
  draw();
}, { passive: false });

canvas.addEventListener('mousedown', (e) => {
  dragging = true; dragStartX = e.clientX; dragStartView = viewStart;
});
window.addEventListener('mouseup', () => dragging = false);
window.addEventListener('mousemove', (e) => {
  if (dragging) {
    const dx = e.clientX - dragStartX;
    const barsPerPx = viewCount / Math.max(1, canvas.clientWidth);
    viewStart = Math.max(0, Math.min(BARS.length - viewCount, dragStartView - dx * barsPerPx));
    draw();
  }
});

window.addEventListener('resize', resizeCanvas);

fetch('/api/data').then(r => {
  if (!r.ok) throw new Error('HTTP ' + r.status);
  return r.json();
}).then(data => {
  RAW = data;
  renderStatsAndTable();
  setTimeframe(1);
  resizeCanvas();
}).catch(err => {
  document.getElementById('sym-badge').textContent = 'Error: ' + err.message;
});
</script>
</body>
</html>
"""


def main() -> None:
    parser = argparse.ArgumentParser(description="Simple Offline Champions Trade Viewer")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8055)
    parser.add_argument("--ticks", default="", help="Optional path to s1_ticks_*.jsonl")
    args = parser.parse_args()

    dataset = load_ticks_jsonl(Path(args.ticks)) if args.ticks else generate_offline_gold_data()
    payload = json.dumps(dataset).encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/api/data":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            else:
                body = HTML_PAGE.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        def do_POST(self) -> None:
            if self.path == "/api/shutdown":
                body = b'{"ok": true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                import threading
                threading.Thread(target=server.shutdown, daemon=True).start()
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Champions Trade Viewer listening on http://{args.host}:{args.port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
