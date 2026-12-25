#!/usr/bin/env python3
"""
Phase 33 vs Amir Real Trades — Zero-Setup Interactive Replay App
Serves exact Phase 33 Soft-KNN OOS results + Amir's ReportHistory-amir.csv trades
on both a 15m Candlestick Chart and a real Bid/Ask Tick Chart with connecting lines.
"""
import bisect
import json
import os
import pickle
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

BUNDLE_PATH = ROOT / "data" / "phase33_amir_bundle.json"
TICK_FILES = {
    "Oct": Path("/tmp/2026-10-ticks.pkl"),
    "Nov": Path("/tmp/2026-11-ticks.pkl"),
    "Dec": Path("/tmp/2026-12-ticks.pkl"),
}

print("[*] Loading bundle...")
with BUNDLE_PATH.open("r", encoding="utf-8") as f:
    BUNDLE_BYTES = f.read().encode("utf-8")

TICK_CACHE = {}
TS_CACHE = {}


def get_month_ticks(month: str):
    if month not in TICK_FILES:
        return [], []
    if month not in TICK_CACHE:
        with TICK_FILES[month].open("rb") as f:
            ticks = pickle.load(f)
        TICK_CACHE[month] = ticks
        TS_CACHE[month] = [float(t.ts) for t in ticks]
    return TICK_CACHE[month], TS_CACHE[month]


HTML_PAGE = """<!DOCTYPE html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Phase 33 vs امیر — چارت کندلی و تیک</title>
<style>
  :root {
    --bg: #0b1120; --panel: #111827; --border: #1f2937;
    --text: #e5e7eb; --muted: #9ca3af;
    --buy: #22c55e; --sell: #ef4444; --accent: #38bdf8; --amir: #f59e0b;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: Tahoma, system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); }
  header { padding: 14px 20px; border-bottom: 1px solid var(--border); background: #0f172a; display: flex; flex-wrap: wrap; gap: 14px; align-items: center; justify-content: space-between; }
  h1 { margin: 0; font-size: 17px; color: #f8fafc; }
  .sub { font-size: 12px; color: var(--muted); margin-top: 3px; }
  .controls { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
  .chk { display: inline-flex; align-items: center; gap: 6px; background: #1e293b; border: 1px solid #334155; padding: 6px 12px; border-radius: 8px; cursor: pointer; font-size: 13px; }
  .chk input { width: 16px; height: 16px; accent-color: var(--amir); cursor: pointer; }
  .btn { background: #1e293b; color: var(--text); border: 1px solid #334155; padding: 6px 12px; border-radius: 8px; cursor: pointer; font-size: 13px; }
  .btn.active { background: var(--accent); color: #0b1120; border-color: var(--accent); font-weight: bold; }
  main { padding: 16px 20px; display: grid; gap: 16px; }
  .card { background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 14px; }
  .card h2 { margin: 0 0 10px 0; font-size: 14px; color: #f1f5f9; display: flex; justify-content: space-between; align-items: center; }
  .stats-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(360px, 1fr)); gap: 14px; }
  table { width: 100%; border-collapse: collapse; font-size: 12px; }
  th, td { padding: 7px 8px; border-bottom: 1px solid var(--border); text-align: center; }
  th { background: #0f172a; color: #cbd5e1; font-weight: 600; }
  tr.pos { color: var(--buy); } .pos { color: var(--buy); } .neg { color: var(--sell); }
  .badge { display: inline-block; padding: 2px 7px; border-radius: 999px; font-size: 11px; font-weight: bold; }
  .b-buy { background: rgba(34,197,94,.15); color: var(--buy); }
  .b-sell { background: rgba(239,68,68,.15); color: var(--sell); }
  .b-amir { background: rgba(245,158,11,.15); color: var(--amir); }
  canvas { width: 100%; height: 340px; display: block; background: #090e1a; border: 1px solid var(--border); border-radius: 8px; }
  .legend { display: flex; gap: 14px; flex-wrap: wrap; font-size: 12px; color: var(--muted); }
  .dot { display: inline-block; width: 9px; height: 9px; border-radius: 50%; margin-left: 4px; vertical-align: middle; }
  .trade-list { max-height: 280px; overflow-y: auto; border: 1px solid var(--border); border-radius: 8px; }
  .trade-list tr { cursor: pointer; }
  .trade-list tr:hover { background: #1e293b; }
  .trade-list tr.selected { background: rgba(56,189,248,.18); }
  .kpi-row { display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 10px; }
  .kpi { background: #0f172a; border: 1px solid var(--border); border-radius: 8px; padding: 8px 12px; min-width: 120px; }
  .kpi .lbl { font-size: 11px; color: var(--muted); }
  .kpi .val { font-size: 15px; font-weight: bold; margin-top: 2px; }
</style>
</head>
<body>
<header>
  <div>
    <h1>فاز ۳۳ (Soft-KNN · GS=±350 · 0.01L) در مقایسه با معاملات واقعی امیر</h1>
    <div class="sub">پیش‌فرض دقیق بدون نیاز به تغییر تنظیمات | دیتاست تمیز Oct–Dec 2026 OOS (فیت سپتامبر، 5,685,013 تیک، bid/ask واقعی)</div>
  </div>
  <div class="controls">
    <button class="btn active" data-m="Oct">اکتبر</button>
    <button class="btn" data-m="Nov">نوامبر</button>
    <button class="btn" data-m="Dec">دسامبر</button>
    <label class="chk">
      <input type="checkbox" id="chk-ours" checked />
      <span>نمایش معاملات ما (فاز ۳۳)</span>
    </label>
    <label class="chk">
      <input type="checkbox" id="chk-amir" checked />
      <span>نمایش معاملات امیر</span>
    </label>
  </div>
</header>

<main>
  <div class="kpi-row" id="kpis"></div>

  <div class="stats-grid">
    <div class="card">
      <h2>جدول آماری معاملات ما — فاز ۳۳ Soft-KNN (کمیسیون $5/Lot و $0.50)</h2>
      <table id="tbl-ours-stats"></table>
    </div>
    <div class="card">
      <h2>جدول آماری معاملات واقعی امیر (ReportHistory-amir.csv)</h2>
      <table id="tbl-amir-stats"></table>
    </div>
  </div>

  <div class="card">
    <h2>
      <span>چارت کندلی ۱۵ دقیقه‌ای (شروع و پایان هر معامله با خط متصل)</span>
      <span class="legend">
        <span><span class="dot" style="background:var(--buy)"></span>خرید (سبز)</span>
        <span><span class="dot" style="background:var(--sell)"></span>فروش (قرمز)</span>
        <span><span class="dot" style="background:var(--amir)"></span>خط‌چین = امیر</span>
      </span>
    </h2>
    <canvas id="c-candle" width="1400" height="340"></canvas>
  </div>

  <div class="card">
    <h2>
      <span id="tick-title">چارت تیک واقعی (برای زوم روی هر معامله از جدول زیر کلیک کنید)</span>
      <span class="legend">
        <span>خط آبی = قیمت Mid تیک‌به‌تیک</span>
        <span><span class="dot" style="background:var(--buy)"></span>شروع/پایان خرید</span>
        <span><span class="dot" style="background:var(--sell)"></span>شروع/پایان فروش</span>
      </span>
    </h2>
    <canvas id="c-tick" width="1400" height="340"></canvas>
  </div>

  <div class="card">
    <h2>
      <span>فهرست معاملات ماه انتخاب‌شده (کلیک = نمایش در هر دو چارت کندلی و تیک)</span>
      <span class="controls">
        <button class="btn active" id="tab-ours">معاملات ما (فاز ۳۳)</button>
        <button class="btn" id="tab-amir">معاملات امیر</button>
      </span>
    </h2>
    <div class="trade-list">
      <table id="tbl-trades"></table>
    </div>
  </div>
</main>

<script>
let DATA = null;
let curMonth = "Oct";
let listTab = "ours";
let selectedTrade = null;
let curTicks = [];

const fmtMoney = (v) => (v >= 0 ? "+$" : "-$") + Math.abs(v).toFixed(2);
const fmtTime = (ts) => {
  const d = new Date(ts * 1000);
  return d.toISOString().slice(5, 16).replace("T", " ");
};

async function init() {
  const r = await fetch("/api/data");
  DATA = await r.json();
  renderStats();
  selectFirstTrade();
  drawCandleChart();
  await loadTicksForSelected();
}

function renderStats() {
  const ob = DATA.our_stats.total.broker;
  const ot = DATA.our_stats.total.ticket;
  const am = DATA.amir_stats.total;
  document.getElementById("kpis").innerHTML = `
    <div class="kpi"><div class="lbl">فاز ۳۳ OOS ($5/Lot)</div><div class="val ${ob.net>=0?'pos':'neg'}">${fmtMoney(ob.net)} | PF ${ob.pf}</div></div>
    <div class="kpi"><div class="lbl">نرخ برد فاز ۳۳</div><div class="val">${ob.wr}% (${ob.wins}/${ob.n})</div></div>
    <div class="kpi"><div class="lbl">بالانس نهایی ($2,000)</div><div class="val pos">$${ob.final_bal.toFixed(2)}</div></div>
    <div class="kpi"><div class="lbl">حداکثر افت شناور</div><div class="val neg">-$${ob.max_float_dd.toFixed(2)}</div></div>
    <div class="kpi"><div class="lbl">فاز ۳۳ OOS ($0.50)</div><div class="val ${ot.net>=0?'pos':'neg'}">${fmtMoney(ot.net)} | PF ${ot.pf}</div></div>
    <div class="kpi"><div class="lbl">امیر OOS (Oct–Dec)</div><div class="val ${am.net>=0?'pos':'neg'}">${fmtMoney(am.net)} | PF ${am.pf} | WR ${am.wr}%</div></div>
  `;

  let oh = `<tr><th>ماه</th><th>N</th><th>برد/باخت</th><th>WR</th><th>سود ($5/Lot)</th><th>PF</th><th>سود ($0.50)</th><th>PF</th></tr>`;
  for (const m of ["Oct", "Nov", "Dec"]) {
    const b = DATA.our_stats.monthly[m].broker;
    const t = DATA.our_stats.monthly[m].ticket;
    oh += `<tr><td>${m}</td><td>${b.n}</td><td>${b.wins}/${b.losses}</td><td>${b.wr}%</td>
      <td class="${b.net>=0?'pos':'neg'}">${fmtMoney(b.net)}</td><td>${b.pf}</td>
      <td class="${t.net>=0?'pos':'neg'}">${fmtMoney(t.net)}</td><td>${t.pf}</td></tr>`;
  }
  oh += `<tr style="font-weight:bold;background:#0f172a"><td>جمع OOS</td><td>${ob.n}</td><td>${ob.wins}/${ob.losses}</td><td>${ob.wr}%</td>
    <td class="${ob.net>=0?'pos':'neg'}">${fmtMoney(ob.net)}</td><td>${ob.pf}</td>
    <td class="${ot.net>=0?'pos':'neg'}">${fmtMoney(ot.net)}</td><td>${ot.pf}</td></tr>`;
  document.getElementById("tbl-ours-stats").innerHTML = oh;

  let ah = `<tr><th>ماه</th><th>N</th><th>برد/باخت</th><th>WR</th><th>سود خالص</th><th>سود کل</th><th>زیان کل</th><th>PF</th></tr>`;
  for (const m of ["Oct", "Nov", "Dec"]) {
    const s = DATA.amir_stats.monthly[m];
    ah += `<tr><td>${m}</td><td>${s.n}</td><td>${s.wins}/${s.losses}</td><td>${s.wr}%</td>
      <td class="${s.net>=0?'pos':'neg'}">${fmtMoney(s.net)}</td><td class="pos">$${s.gp.toFixed(0)}</td><td class="neg">-$${s.gn.toFixed(0)}</td><td>${s.pf}</td></tr>`;
  }
  ah += `<tr style="font-weight:bold;background:#0f172a"><td>جمع OOS</td><td>${am.n}</td><td>${am.wins}/${am.losses}</td><td>${am.wr}%</td>
    <td class="${am.net>=0?'pos':'neg'}">${fmtMoney(am.net)}</td><td class="pos">$${am.gp.toFixed(0)}</td><td class="neg">-$${am.gn.toFixed(0)}</td><td>${am.pf}</td></tr>`;
  document.getElementById("tbl-amir-stats").innerHTML = ah;
}

function selectFirstTrade() {
  const list = (listTab === "ours" ? DATA.our_trades : DATA.amir_trades).filter(t => t.month === curMonth);
  selectedTrade = list[0] || null;
  renderTradeList();
}

function renderTradeList() {
  const isOurs = listTab === "ours";
  const list = (isOurs ? DATA.our_trades : DATA.amir_trades).filter(t => t.month === curMonth);
  let h = isOurs
    ? `<tr><th>شناسه</th><th>جهت</th><th>ورود</th><th>خروج</th><th>قیمت ورود</th><th>قیمت خروج</th><th>سود ($5/Lot)</th><th>خروج</th><th>رژیم</th></tr>`
    : `<tr><th>پوزیشن</th><th>جهت</th><th>حجم</th><th>ورود</th><th>خروج</th><th>قیمت ورود</th><th>قیمت خروج</th><th>سود خالص</th></tr>`;
  const maxShow = isOurs ? list.length : Math.min(list.length, 300);
  for (let i = 0; i < maxShow; i++) {
    const t = list[i];
    const sel = selectedTrade && ((isOurs && selectedTrade.id === t.id) || (!isOurs && selectedTrade.position_id === t.position_id)) ? "selected" : "";
    const badge = t.direction === "BUY" ? `<span class="badge b-buy">BUY</span>` : `<span class="badge b-sell">SELL</span>`;
    if (isOurs) {
      h += `<tr class="${sel}" data-idx="${i}"><td>${t.id}</td><td>${badge}</td><td>${fmtTime(t.entry_ts)}</td><td>${fmtTime(t.exit_ts)}</td>
        <td>${t.entry_price}</td><td>${t.exit_price}</td><td class="${t.pnl_b>=0?'pos':'neg'}">${fmtMoney(t.pnl_b)}</td><td>${t.exit_reason}</td><td>C${t.cluster_id}</td></tr>`;
    } else {
      h += `<tr class="${sel}" data-idx="${i}"><td>${t.position_id}</td><td>${badge}</td><td>${t.volume}</td><td>${fmtTime(t.entry_ts)}</td><td>${fmtTime(t.exit_ts)}</td>
        <td>${t.entry_price}</td><td>${t.exit_price}</td><td class="${t.pnl>=0?'pos':'neg'}">${fmtMoney(t.pnl)}</td></tr>`;
    }
  }
  const el = document.getElementById("tbl-trades");
  el.innerHTML = h;
  el.querySelectorAll("tr[data-idx]").forEach(tr => {
    tr.addEventListener("click", async () => {
      selectedTrade = list[Number(tr.dataset.idx)];
      renderTradeList();
      drawCandleChart();
      await loadTicksForSelected();
    });
  });
}

function drawCandleChart() {
  const canvas = document.getElementById("c-candle");
  const ctx = canvas.getContext("2d");
  const W = canvas.width, H = canvas.height;
  ctx.clearRect(0, 0, W, H);
  const candles = DATA.candles_15m[curMonth] || [];
  if (!candles.length) return;

  const padL = 58, padR = 16, padT = 16, padB = 26;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const minTs = candles[0][0], maxTs = candles[candles.length - 1][0];
  let minP = Infinity, maxP = -Infinity;
  for (const c of candles) { if (c[3] < minP) minP = c[3]; if (c[2] > maxP) maxP = c[2]; }
  const margin = (maxP - minP) * 0.05 || 1;
  minP -= margin; maxP += margin;
  const xOf = (ts) => padL + ((ts - minTs) / Math.max(1, maxTs - minTs)) * plotW;
  const yOf = (p) => padT + (1 - (p - minP) / Math.max(0.01, maxP - minP)) * plotH;

  // Grid & Y labels
  ctx.strokeStyle = "#1e293b"; ctx.fillStyle = "#94a3b8"; ctx.font = "11px Tahoma";
  for (let i = 0; i <= 5; i++) {
    const p = minP + (maxP - minP) * (i / 5);
    const y = yOf(p);
    ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke();
    ctx.fillText(p.toFixed(1), 6, y + 4);
  }

  // Candles
  const cw = Math.max(1, plotW / candles.length * 0.65);
  for (const c of candles) {
    const x = xOf(c[0]);
    const yo = yOf(c[1]), yh = yOf(c[2]), yl = yOf(c[3]), yc = yOf(c[4]);
    const up = c[4] >= c[1];
    ctx.strokeStyle = up ? "#16a34a" : "#dc2626";
    ctx.fillStyle = up ? "#16a34a" : "#dc2626";
    ctx.beginPath(); ctx.moveTo(x, yh); ctx.lineTo(x, yl); ctx.stroke();
    const top = Math.min(yo, yc), h = Math.max(1, Math.abs(yc - yo));
    ctx.fillRect(x - cw/2, top, cw, h);
  }

  function drawTrades(trades, dashed) {
    ctx.save();
    if (dashed) ctx.setLineDash([4, 3]);
    for (const t of trades) {
      const col = t.direction === "BUY" ? "#22c55e" : "#ef4444";
      const x1 = xOf(t.entry_ts), y1 = yOf(t.entry_price);
      const x2 = xOf(t.exit_ts), y2 = yOf(t.exit_price);
      const isSel = selectedTrade && ((selectedTrade.id && selectedTrade.id === t.id) || (selectedTrade.position_id && selectedTrade.position_id === t.position_id));
      ctx.strokeStyle = isSel ? "#38bdf8" : col;
      ctx.lineWidth = isSel ? 2.6 : (dashed ? 0.9 : 1.5);
      ctx.globalAlpha = isSel ? 1.0 : (dashed ? 0.45 : 0.9);
      ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
      const r = isSel ? 5 : (dashed ? 2.2 : 3.2);
      ctx.fillStyle = col;
      ctx.beginPath(); ctx.arc(x1, y1, r, 0, Math.PI * 2); ctx.fill();
      ctx.beginPath(); ctx.arc(x2, y2, r, 0, Math.PI * 2); ctx.fill();
    }
    ctx.restore();
  }

  if (document.getElementById("chk-amir").checked) {
    drawTrades(DATA.amir_trades.filter(t => t.month === curMonth), true);
  }
  if (document.getElementById("chk-ours").checked) {
    drawTrades(DATA.our_trades.filter(t => t.month === curMonth), false);
  }
}

async function loadTicksForSelected() {
  if (!selectedTrade) { curTicks = []; drawTickChart(); return; }
  const dur = Math.max(120, selectedTrade.exit_ts - selectedTrade.entry_ts);
  const pad = Math.max(90, dur * 0.25);
  const start = selectedTrade.entry_ts - pad;
  const end = selectedTrade.exit_ts + pad;
  const label = selectedTrade.id ? `${selectedTrade.id} (${selectedTrade.direction}, ${fmtMoney(selectedTrade.pnl_b)})` : `Amir #${selectedTrade.position_id} (${selectedTrade.direction}, ${fmtMoney(selectedTrade.pnl)})`;
  document.getElementById("tick-title").textContent = `چارت تیک واقعی — ${label}`;
  const r = await fetch(`/api/ticks?month=${curMonth}&start=${start}&end=${end}`);
  const j = await r.json();
  curTicks = j.ticks || [];
  drawTickChart();
}

function drawTickChart() {
  const canvas = document.getElementById("c-tick");
  const ctx = canvas.getContext("2d");
  const W = canvas.width, H = canvas.height;
  ctx.clearRect(0, 0, W, H);
  if (!curTicks.length) {
    ctx.fillStyle = "#94a3b8"; ctx.font = "13px Tahoma";
    ctx.fillText("تیکی در این بازه یافت نشد.", W / 2 - 70, H / 2);
    return;
  }
  const padL = 62, padR = 16, padT = 18, padB = 26;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const minTs = curTicks[0][0], maxTs = curTicks[curTicks.length - 1][0];
  let minP = Infinity, maxP = -Infinity;
  for (const t of curTicks) { if (t[1] < minP) minP = t[1]; if (t[1] > maxP) maxP = t[1]; }
  if (selectedTrade) {
    minP = Math.min(minP, selectedTrade.entry_price, selectedTrade.exit_price);
    maxP = Math.max(maxP, selectedTrade.entry_price, selectedTrade.exit_price);
  }
  const margin = (maxP - minP) * 0.08 || 0.5;
  minP -= margin; maxP += margin;
  const xOf = (ts) => padL + ((ts - minTs) / Math.max(0.01, maxTs - minTs)) * plotW;
  const yOf = (p) => padT + (1 - (p - minP) / Math.max(0.01, maxP - minP)) * plotH;

  ctx.strokeStyle = "#1e293b"; ctx.fillStyle = "#94a3b8"; ctx.font = "11px Tahoma";
  for (let i = 0; i <= 5; i++) {
    const p = minP + (maxP - minP) * (i / 5);
    const y = yOf(p);
    ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke();
    ctx.fillText(p.toFixed(2), 6, y + 4);
  }

  ctx.strokeStyle = "#38bdf8"; ctx.lineWidth = 1.4;
  ctx.beginPath();
  curTicks.forEach((t, i) => {
    const x = xOf(t[0]), y = yOf(t[1]);
    if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
  });
  ctx.stroke();

  function drawWindowTrades(trades, dashed) {
    ctx.save();
    if (dashed) ctx.setLineDash([5, 4]);
    for (const t of trades) {
      if (t.exit_ts < minTs || t.entry_ts > maxTs) continue;
      const col = t.direction === "BUY" ? "#22c55e" : "#ef4444";
      const x1 = xOf(t.entry_ts), y1 = yOf(t.entry_price);
      const x2 = xOf(t.exit_ts), y2 = yOf(t.exit_price);
      ctx.strokeStyle = col; ctx.lineWidth = dashed ? 1.5 : 2.6;
      ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
      ctx.fillStyle = col;
      ctx.beginPath(); ctx.arc(x1, y1, dashed ? 3.5 : 5, 0, Math.PI * 2); ctx.fill();
      ctx.beginPath(); ctx.arc(x2, y2, dashed ? 3.5 : 5, 0, Math.PI * 2); ctx.fill();
    }
    ctx.restore();
  }

  if (document.getElementById("chk-amir").checked) {
    drawWindowTrades(DATA.amir_trades.filter(t => t.month === curMonth), true);
  }
  if (document.getElementById("chk-ours").checked) {
    drawWindowTrades(DATA.our_trades.filter(t => t.month === curMonth), false);
  }
}

document.querySelectorAll("button[data-m]").forEach(btn => {
  btn.addEventListener("click", async () => {
    document.querySelectorAll("button[data-m]").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    curMonth = btn.dataset.m;
    selectFirstTrade();
    drawCandleChart();
    await loadTicksForSelected();
  });
});
document.getElementById("chk-ours").addEventListener("change", () => { drawCandleChart(); drawTickChart(); });
document.getElementById("chk-amir").addEventListener("change", () => { drawCandleChart(); drawTickChart(); });
document.getElementById("tab-ours").addEventListener("click", () => {
  listTab = "ours";
  document.getElementById("tab-ours").classList.add("active");
  document.getElementById("tab-amir").classList.remove("active");
  selectFirstTrade(); drawCandleChart(); loadTicksForSelected();
});
document.getElementById("tab-amir").addEventListener("click", () => {
  listTab = "amir";
  document.getElementById("tab-amir").classList.add("active");
  document.getElementById("tab-ours").classList.remove("active");
  selectFirstTrade(); drawCandleChart(); loadTicksForSelected();
});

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
            self._send(200, BUNDLE_BYTES, "application/json; charset=utf-8")
        elif parsed.path == "/api/ticks":
            qs = parse_qs(parsed.query)
            month = qs.get("month", ["Oct"])[0]
            start = float(qs.get("start", ["0"])[0])
            end = float(qs.get("end", ["0"])[0])
            ticks, ts_list = get_month_ticks(month)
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
    port = int(os.environ.get("PORT", "8765"))
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"[+] Phase 33 vs Amir Replay App listening on http://0.0.0.0:{port}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
