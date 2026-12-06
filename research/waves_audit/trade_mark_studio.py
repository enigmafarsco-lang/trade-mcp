#!/usr/bin/env python3
"""trade_mark_studio.py — نمایش آفلاینٔ دادهٔ M1/تیک روی مرورگر + علامت‌گذاری معاملات.

    python3 trade_mark_studio.py                       # دادهٔ نمونه (همان ۱۳:۳۰ِ ۴ دسامبر)
    python3 trade_mark_studio.py --csv /path/bars.csv  # CSV: (ts,datetime,o,h,l,c) یا (ts,date,time,o,h,l,c) — هر دو خوانده می‌شوند
    python3 trade_mark_studio.py --ticks /path/ticks.jsonl
    python3 trade_mark_studio.py --port 8801

صفحه در http://127.0.0.1:8801 باز می‌شود. هیچ سفارشی فرستاده نمی‌شود (ORDERS=0).
هیچ فایلی نوشته نمی‌شود؛ فقط می‌خواند و نمایش می‌دهد. نیازی به اینترنت ندارد.

سه حالت کار:
  ۱) نمایش کندل M1 (یا هر CSV با ستون‌های ts,datetime,open,high,low,close)
  ۲) نمایش لاین تیک (JSONL: {"ts":...,"bid":...,"ask":...})
  ۳) جعبهٔ «پیست داده» — همان چیزی که مالک نشان داد: خطوط را کپی/پیست کن
     و همان‌جا روی چارت بیاید؛ نیازی به ذخیرهٔ فایل نیست.

۴) «معامله‌گر کاغذی — بازپخش مثل اکسپرت»:
  روی کندل‌های لودشده، همان قواعد اکسپرت (شکست سطحِ ۲۴۰ کندل بسته + رنج ≥ ۲× میانهٔ ۶۰)
  اجرا می‌شود و سبدهای خودکار روی چارت (خط‌چین بنفش) و لیست کناری نشان داده می‌شوند.
  ورود = «level» (قیمت سطح) — هیچ سفارشی نمی‌رود؛ فقط محاسبه + نمایش + کپی JSON.
  پر شدنِ پایهٔ ۲ تا ۱۰ روی رنجِ کندل فرض می‌شود (خوشبینانه)؛ مسیر داخل کندل معلوم نیست.

روش علامت‌گذاری (با موس):
  ۱) دکمهٔ «خرید» یا «فروش» را بزن
  ۲) یک‌بار روی نمودار کلیک کن = ورود
  ۳) دومین کلیک روی نمودار = خروج — نقطهٔ ورود/خروج با خط وصل می‌شود
     و سود/زیان (با حجم دلخواه، پیش‌فرض ۰.۱ لات) نشان داده می‌شود
  ۴) «کپی JSON معاملات» — کل معاملات را برای من کپی می‌کنی
"""
from __future__ import annotations

import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

DEMO = [
    (1796390160, "2026-12-04 13:16", 3632.85, 3637.69, 3632.27, 3637.22),
    (1796390220, "2026-12-04 13:17", 3637.43, 3638.90, 3637.20, 3638.11),
    (1796390280, "2026-12-04 13:18", 3638.11, 3638.80, 3637.42, 3638.34),
    (1796390340, "2026-12-04 13:19", 3638.34, 3639.34, 3637.48, 3639.15),
    (1796390400, "2026-12-04 13:20", 3638.95, 3639.89, 3634.04, 3635.45),
    (1796390460, "2026-12-04 13:21", 3635.44, 3636.40, 3633.58, 3636.11),
    (1796390520, "2026-12-04 13:22", 3635.97, 3638.19, 3635.49, 3637.22),
    (1796390580, "2026-12-04 13:23", 3637.02, 3637.61, 3636.28, 3636.89),
    (1796390640, "2026-12-04 13:24", 3636.92, 3640.51, 3636.44, 3638.97),
    (1796390700, "2026-12-04 13:25", 3638.96, 3639.30, 3633.95, 3636.45),
    (1796390760, "2026-12-04 13:26", 3636.56, 3637.47, 3635.54, 3637.07),
    (1796390820, "2026-12-04 13:27", 3636.82, 3638.37, 3636.39, 3637.32),
    (1796390880, "2026-12-04 13:28", 3636.99, 3638.65, 3636.43, 3637.33),
    (1796390940, "2026-12-04 13:29", 3637.30, 3640.26, 3637.12, 3638.94),
    (1796391000, "2026-12-04 13:30", 3638.92, 3692.78, 3637.61, 3690.95),
    (1796391060, "2026-12-04 13:31", 3691.15, 3705.70, 3688.84, 3700.91),
    (1796391120, "2026-12-04 13:32", 3700.30, 3704.45, 3690.90, 3691.56),
    (1796391180, "2026-12-04 13:33", 3691.56, 3699.27, 3688.95, 3690.53),
    (1796391240, "2026-12-04 13:34", 3690.93, 3705.93, 3690.74, 3705.17),
    (1796391300, "2026-12-04 13:35", 3704.60, 3705.59, 3690.43, 3690.43),
    (1796391360, "2026-12-04 13:36", 3690.44, 3705.62, 3690.33, 3699.74),
    (1796391420, "2026-12-04 13:37", 3699.71, 3704.25, 3697.47, 3701.12),
    (1796391480, "2026-12-04 13:38", 3702.18, 3710.55, 3701.92, 3704.62),
    (1796391540, "2026-12-04 13:39", 3705.18, 3706.71, 3702.94, 3703.71),
    (1796391600, "2026-12-04 13:40", 3704.17, 3704.84, 3698.62, 3700.23),
    (1796391660, "2026-12-04 13:41", 3700.19, 3713.66, 3700.19, 3710.85),
    (1796391720, "2026-12-04 13:42", 3710.92, 3713.58, 3707.35, 3711.18),
    (1796391780, "2026-12-04 13:43", 3711.45, 3713.31, 3706.92, 3707.06),
    (1796391840, "2026-12-04 13:44", 3707.20, 3713.33, 3706.02, 3710.07),
    (1796391900, "2026-12-04 13:45", 3709.64, 3710.07, 3698.85, 3706.49),
    (1796391960, "2026-12-04 13:46", 3706.69, 3707.17, 3698.73, 3705.27),
]

PAGE = r"""<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<title>ترید مارک استودیو — نمایش آفلاین M1 و تیک</title>
<style>
  body { font-family: Tahoma, system-ui, sans-serif; background:#0e1117; color:#dfe6ee;
         margin:0; display:flex; flex-direction:column; height:100vh; }
  header { display:flex; gap:10px; align-items:center; padding:6px 10px; background:#161b22;
           border-bottom:1px solid #2d333b; flex-wrap:wrap; }
  button { background:#1f6feb; color:#fff; border:0; border-radius:6px;
           padding:6px 12px; font-size:13px; cursor:pointer; }
  button.sell { background:#d1303a; }
  button.gray { background:#30363d; }
  button.tool-active { outline:3px solid #ffd33d; }
  input, select { background:#0d1117; color:#dfe6ee; border:1px solid #30363d;
                  border-radius:6px; padding:5px 7px; font-size:13px; }
  main { display:flex; flex:1; min-height:0; }
  #wrap { flex:1; position:relative; background:#0e1117; }
  canvas { width:100%; height:100%; display:block; cursor:crosshair; }
  #side { width:280px; border-inline-start:1px solid #2d333b; background:#11161d;
          padding:8px; overflow:auto; font-size:12px; }
  #side h3 { font-size:13px; margin:6px 0 4px; color:#8b949e; }
  .trade { border:1px solid #2d333b; border-radius:6px; padding:5px; margin-bottom:6px; }
  .buy { color:#3fb950; } .selltx { color:#f85149; }
  #pastePane { margin-top:8px; }
  #pastePane textarea { width:100%; height:110px; box-sizing:border-box; background:#0d1117;
                        color:#dfe6ee; border:1px solid #30363d; border-radius:6px;
                        font-family:monospace; font-size:10px; direction:ltr; }
  #hud { position:absolute; top:6px; inset-inline-start:8px; background:rgba(13,17,23,.75);
         border:1px solid #30363d; border-radius:6px; padding:4px 8px; font-size:11px;
         pointer-events:none; }
  .big { font-size:15px; font-weight:bold; }
  #autoSummary { font-size:11px; color:#8b949e; margin:4px 0; line-height:1.7; }
  .auto-trade { border-color:#6e40c9 !important; }
  .auto-trade b { color:#d2a8ff; }
  #autoList .trade { cursor:default; }
</style>
</head>
<body>
<header>
  <span class="big">ترید مارک استودیو</span>
  <span id="symbol" style="color:#8b949e"></span>
  <button id="buyBtn">خرید → ورود</button>
  <button id="sellBtn" class="sell">فروش → ورود</button>
  <button id="exitBtn" class="gray">خروج از معامله باز</button>
  <button id="delBtn" class="gray">حذف آخرین معامله</button>
  <button id="clearBtn" class="gray">پاک کردن همه</button>
  <button id="copyBtn">کپی JSON معاملات</button>
  <button id="pngBtn" class="gray">دانلود تصویر</button>
  <label>حجم/لات:
     <input id="lotInput" type="number" step="0.01" value="0.1" style="width:64px">
  </label>
  <span id="ordersNote" style="color:#8b949e; font-size:11px">ORDERS=0 — هیچ سفارش واقعی نمی‌رود</span>
</header>
<main>
  <div id="wrap">
    <canvas id="cv"></canvas>
    <div id="hud"></div>
  </div>
  <div id="side">
    <h3>معاملات ثبت‌شده</h3>
    <div id="tradeList">هیچ معامله‌ای ثبت نشده</div>
    <div id="totals" class="big" style="margin-top:6px"></div>
    <h3>معامله‌گر کاغذی — بازپخش مثل اکسپرت</h3>
    <div style="font-size:10px;color:#8b949e;line-height:1.7">
      فقط محاسبه و نمایش است؛ هیچ سفارشی نمی‌رود. سطح ورود = شکستِ بالاترین/پایین‌ترین کندل‌های
      ۲۴۰ بستهٔ قبل (مثل اکسپرت، ورود «level»). کندل M1 مسیر داخل کندل را نشان نمی‌دهد،
      پس پر شدنِ پایهٔ ۲ تا ۱۰ روی رنجِ کندل <b>فرضی (خوشبینانه)</b> است.
    </div>
    <label style="font-size:11px;display:block;margin:4px 0">ساعت‌های UTC مجاز (با کاما — خالی = همه):
      <input id="sessInput" style="width:120px" value="13,14,15,1,2">
    </label>
    <div style="display:flex; gap:6px; margin:4px 0">
      <button id="autoRunBtn" style="flex:1">▶ اجرای بازپخش</button>
      <button id="autoClearBtn" class="gray">پاک کردن خودکار</button>
    </div>
    <div id="autoSummary"></div>
    <div id="autoList"></div>
    <button id="autoCopyBtn" class="gray" style="width:100%; margin-top:2px">کپی JSON نتایج خودکار</button>
    <div id="pastePane">
      <h3>پیست داده (جایگزین فایل)</h3>
      <div style="color:#8b949e; font-size:10px; direction:ltr; text-align:left">
        1796390160,2026-12-04 13:16,3632.85,3637.69,3632.27,3637.22<br>
        {"ts":1796391000.123,"bid":3638.92,"ask":3639.52}
      </div>
      <textarea id="pasteBox" spellcheck="false"></textarea>
      <button id="pasteBtn" style="margin-top:4px; width:100%">نمایش</button>
      <button id="resetDemoBtn" class="gray" style="margin-top:4px; width:100%">بازگشت به دادهٔ نمونه</button>
    </div>
  </div>
</main>
<script>
"use strict";
const cv = document.getElementById('cv');
const ctx = cv.getContext('2d');
const hud = document.getElementById('hud');

let mode = 'bars';            // 'bars' | 'ticks'
let bars = [];                // {t(sec), o,h,l,c}
let ticks = [];               // {t(sec), mid}
let view = {start: 0, end: 1};
const MIN_BAR = 0.0001;

let tool = 'buy';             // 'buy' | 'sell' | 'exit' | 'none'
let pending = null;           // {side, entry_t, entry_p}
let trades = [];              // completed trades
let autoTrades = [];          // basket trades from the paper replay engine
let autoRan = false;
let symbol = 'XAUUSD_i';

// ==== PAPER ENGINE START ====
// همان قواعد اکسپرت (ورود level) روی کندل‌های لودشده — فقط محاسبه، بدون سفارش.
const PAPER = {LOOKBACK: 240, MED: 60, BARX: 2.0, LEG_STEP: 1.0, MAX_LEGS: 10,
               LOT: 0.1, GIVEBACK: 1.0, MAXHOLD_SEC: 150, COOLDOWN_SEC: 20};
function paperMedian(a){
  const s = [...a].sort((x, y) => x - y);
  const n = s.length;
  return (n % 2) ? s[(n - 1) / 2] : 0.5 * (s[n / 2 - 1] + s[n / 2]);
}
function paperSim(barsArr, sessionHours){
  // sessionHours: Set از عدد ساعت UTC، یا null = همهٔ ساعات
  const n = barsArr.length, out = [];
  let cooldownUntil = 0;
  let i = PAPER.LOOKBACK + PAPER.MED + 1;
  while (i < n){
    const b = barsArr[i];
    const t = b.t;
    if (t >= cooldownUntil){
      const hour = new Date(t * 1000).getUTCHours();
      if (sessionHours === null || sessionHours.has(hour)){
        let lvlHi = -Infinity, lvlLo = Infinity;
        for (let k = i - PAPER.LOOKBACK; k < i; k++){
          const x = barsArr[k];
          if (x.h > lvlHi) lvlHi = x.h;
          if (x.l < lvlLo) lvlLo = x.l;
        }
        const med = paperMedian(barsArr.slice(i - PAPER.MED, i).map(x => x.h - x.l));
        const rng = b.h - b.l;
        let side = 0;
        if (b.h > lvlHi) side = 1; else if (b.l < lvlLo) side = -1;
        if (med > 0 && rng >= PAPER.BARX * med && side !== 0){
          const entry = (side > 0) ? lvlHi : lvlLo;
          // شبیه‌سازی سبد
          const legs = [entry];
          let lastLeg = entry, peak = entry;
          let exitPx = null, exitReason = '', exitTs = t, exitBar = i;
          for (let j = i; j < n; j++){
            const bj = barsArr[j];
            if (side > 0){
              if (bj.h > peak) peak = bj.h;
              while (legs.length < PAPER.MAX_LEGS && bj.h >= lastLeg + PAPER.LEG_STEP){
                lastLeg += PAPER.LEG_STEP; legs.push(lastLeg);
              }
              if (j > i && bj.l <= peak - PAPER.GIVEBACK){  // کندلِ ورود: توقف از کندلِ بعد
                exitPx = peak - PAPER.GIVEBACK; exitReason = 'برگشت $۱ از قله'; exitTs = bj.t; exitBar = j; break;
              }
              if (j > i && bj.h < peak){
                exitPx = bj.c; exitReason = 'شتاب خوابید (کندل)'; exitTs = bj.t; exitBar = j; break;
              }
            } else {
              if (bj.l < peak) peak = bj.l;
              while (legs.length < PAPER.MAX_LEGS && bj.l <= lastLeg - PAPER.LEG_STEP){
                lastLeg -= PAPER.LEG_STEP; legs.push(lastLeg);
              }
              if (j > i && bj.h >= peak + PAPER.GIVEBACK){  // کندلِ ورود: توقف از کندلِ بعد
                exitPx = peak + PAPER.GIVEBACK; exitReason = 'برگشت $۱ از کف'; exitTs = bj.t; exitBar = j; break;
              }
              if (j > i && bj.l > peak){
                exitPx = bj.c; exitReason = 'شتاب خوابید (کندل)'; exitTs = bj.t; exitBar = j; break;
              }
            }
            if (bj.t - t >= PAPER.MAXHOLD_SEC){
              exitPx = bj.c; exitReason = '۱۵۰ ثانیه'; exitTs = bj.t; exitBar = j; break;
            }
            if (j - i >= 20){
              exitPx = bj.c; exitReason = '۲۰ کندل'; exitTs = bj.t; exitBar = j; break;
            }
          }
          if (exitPx === null){ exitPx = barsArr[n-1].c; exitReason = 'پایان داده'; exitTs = barsArr[n-1].t; exitBar = n - 1; }
          const pnl = legs.reduce((a, p) => a + side * (exitPx - p), 0) * 100 * PAPER.LOT;
          out.push({side: side > 0 ? 'buy' : 'sell', entry_t: t, entry_p: entry,
                    exit_t: exitTs, exit_p: exitPx, legs: legs.length,
                    reason: exitReason, pnl, lot: PAPER.LOT});
          cooldownUntil = exitTs + PAPER.COOLDOWN_SEC;
          i = exitBar + 1;
          continue;
        }
      }
    }
    i += 1;
  }
  return out;
}
// ==== PAPER ENGINE END ====

// ---------- بارگذاری ----------
const DEMO = __DEMO_JSON__;

function setData(payload, sym){
  mode = payload.mode;
  symbol = sym || payload.symbol || 'XAUUSD_i';
  document.getElementById('symbol').textContent = symbol;
  trades = []; pending = null;
  autoTrades = []; autoRan = false;
  if (mode === 'bars') {
    bars = payload.rows.map(r => ({t:+r[0], o:+r[2], h:+r[3], l:+r[4], c:+r[5]}));
    ticks = [];
  } else {
    ticks = payload.rows.map(r => ({t:+r[0], mid: 0.5*(r[1]+r[2])}));
    bars = [];
  }
  resetView(true);
  renderTrades();
  renderAutoTrades();
}
function resetView(fit){
  const arr = (mode==='bars') ? bars : ticks;
  if (!arr.length) { view = {start:0,end:1}; return; }
  view = {start: arr[0].t, end: arr[arr.length-1].t + 1};
  draw();
}

// ---------- نمایش ----------
function resize(){
  const r = cv.parentElement.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  cv.width = Math.floor(r.width * dpr);
  cv.height = Math.floor(r.height * dpr);
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  draw();
}
window.addEventListener('resize', resize);

function visibleStats(){
  const arr = (mode==='bars') ? bars : ticks;
  let lo = Infinity, hi = -Infinity;
  for (const b of arr){
    if (b.t + 60 < view.start || b.t > view.end) continue;
    if (mode==='bars'){ if (b.l < lo) lo = b.l; if (b.h > hi) hi = b.h; }
    else { if (b.mid < lo) lo = b.mid; if (b.mid > hi) hi = b.mid; }
  }
  if (!isFinite(lo)) { lo = 0; hi = 1; }
  const pad = (hi - lo) * 0.08 || 1;
  return {lo: lo - pad, hi: hi + pad};
}
function X(t, W){ return (t - view.start) / (view.end - view.start) * W; }
function Y(p, H, st){ return H - (p - st.lo) / (st.hi - st.lo) * H; }

function draw(){
  const W = cv.clientWidth, H = cv.clientHeight;
  ctx.clearRect(0, 0, W, H);
  const st = visibleStats();
  // گرید افقی + برچسب قیمت
  ctx.font = '11px monospace';
  ctx.textAlign = 'left';
  const nGrid = 6;
  for (let i = 0; i <= nGrid; i++){
    const p = st.lo + (st.hi - st.lo) * i / nGrid;
    const y = Y(p, H, st);
    ctx.strokeStyle = '#1c2128'; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(W, y); ctx.stroke();
    ctx.fillStyle = '#8b949e';
    ctx.fillText(p.toFixed(2), 4, y - 2);
  }
  // محور زمان
  const arr = (mode==='bars') ? bars : ticks;
  const t0 = view.start, t1 = view.end;
  const stepLabel = Math.max(1, Math.floor((t1 - t0) / 8));
  for (let t = Math.ceil(t0 / stepLabel) * stepLabel; t <= t1; t += stepLabel){
    const x = X(t, W);
    ctx.strokeStyle = '#1c2128';
    ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, H); ctx.stroke();
    ctx.fillStyle = '#6e7681';
    ctx.fillText(new Date(t*1000).toISOString().slice(11,19), x + 2, H - 4);
  }
  if (mode === 'bars') drawBars(st, W, H); else drawTicks(st, W, H);
  // معاملات (دستی)
  for (const tr of trades) drawTrade(tr, st, W, H, false);
  // معاملاتِ خودکارِ کاغذی — خط‌چین بنفش/نارنجی
  for (const t of autoTrades) drawAutoTrade(t, st, W, H);
  if (pending) drawPending(st, W, H);
  hud.textContent = mode === 'bars'
    ? `کندل: ${bars.length} | نمای فعلی: ${new Date(view.start*1000).toISOString().slice(11,19)} → ${new Date(view.end*1000).toISOString().slice(11,19)}`
    : `تیک: ${ticks.length} | نمای فعلی: ${view.start.toFixed(0)} → ${view.end.toFixed(0)}`;
}
function drawBars(st, W, H){
  const bw = Math.max(2, W / Math.max(1, (view.end - view.start) / 60) * 0.7);
  for (const b of bars){
    if (b.t + 60 < view.start || b.t > view.end) continue;
    const x = X(b.t + 30, W);
    const up = b.c >= b.o;
    ctx.strokeStyle = up ? '#3fb950' : '#f85149';
    ctx.fillStyle = up ? '#238636' : '#da3633';
    const yO = Y(b.o, H, st), yC = Y(b.c, H, st), yH = Y(b.h, H, st), yL = Y(b.l, H, st);
    ctx.lineWidth = Math.max(1, bw * 0.14);
    ctx.beginPath(); ctx.moveTo(x, yH); ctx.lineTo(x, yL); ctx.stroke();
    const top = Math.min(yO, yC), hgt = Math.max(1, Math.abs(yC - yO));
    ctx.fillRect(x - bw / 2, top, bw, hgt);
  }
}
function drawTicks(st, W, H){
  ctx.strokeStyle = '#58a6ff'; ctx.lineWidth = 1.4;
  ctx.beginPath();
  let started = false;
  for (const tk of ticks){
    if (tk.t < view.start || tk.t > view.end) continue;
    const x = X(tk.t, W), y = Y(tk.mid, H, st);
    if (!started){ ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
  }
  ctx.stroke();
}
function drawTrade(tr, st, W, H, isPendingGhost){
  const x1 = X(tr.entry_t, W), y1 = Y(tr.entry_p, H, st);
  const x2 = X(tr.exit_t, W),  y2 = Y(tr.exit_p, H, st);
  const up = tr.side === 'buy';
  const col = (tr.pnl >= 0) ? '#3fb950' : '#f85149';
  ctx.strokeStyle = col; ctx.lineWidth = 2;
  ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
  ctx.fillStyle = up ? '#3fb950' : '#f85149';
  ctx.beginPath(); ctx.arc(x1, y1, 4.5, 0, Math.PI*2); ctx.fill();
  ctx.strokeStyle = '#e6edf3'; ctx.lineWidth = 1;
  ctx.beginPath(); ctx.arc(x2, y2, 4.5, 0, Math.PI*2); ctx.stroke();
  const label = (tr.pnl >= 0 ? '+' : '') + tr.pnl.toFixed(2) + '$';
  ctx.fillStyle = col; ctx.font = 'bold 11px Tahoma';
  const lx = Math.min(Math.max((x1+x2)/2 - 30, 2), W - 64);
  ctx.fillText(label, lx, Math.min(Math.min(y1, y2) - 6, H - 4));
}
function drawAutoTrade(t, st, W, H){
  const x1 = X(t.entry_t, W), y1 = Y(t.entry_p, H, st);
  const x2 = X(t.exit_t, W),  y2 = Y(t.exit_p, H, st);
  const col = t.pnl >= 0 ? '#d2a8ff' : '#f0a020';   // بنفش = کاغذیِ سودده، نارنجی = کاغذیِ زیان
  ctx.save();
  ctx.setLineDash([5, 4]);
  ctx.strokeStyle = col; ctx.lineWidth = 1.5;
  ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
  ctx.setLineDash([]);
  // ورود = لوزی
  ctx.fillStyle = col;
  ctx.beginPath(); ctx.moveTo(x1, y1 - 6); ctx.lineTo(x1 + 5, y1); ctx.lineTo(x1, y1 + 6); ctx.lineTo(x1 - 5, y1); ctx.closePath(); ctx.fill();
  // خروج = دایره توخالی
  ctx.lineWidth = 2; ctx.strokeStyle = col;
  ctx.beginPath(); ctx.arc(x2, y2, 4.5, 0, Math.PI * 2); ctx.stroke();
  ctx.restore();
}
function drawPending(st, W, H){
  const x = X(pending.entry_t, W), y = Y(pending.entry_p, H, st);
  ctx.strokeStyle = '#ffd33d'; ctx.fillStyle = '#ffd33d'; ctx.lineWidth = 2;
  ctx.beginPath(); ctx.arc(x, y, 5.5, 0, Math.PI*2); ctx.fill();
  ctx.font = 'bold 12px Tahoma';
  ctx.fillText(pending.side === 'buy' ? 'ورود خرید ثبت شد' : 'ورود فروش ثبت شد',
               Math.min(x + 8, W - 150), y - 8);
}

// ---------- تعامل موس ----------
let drag = null;
let suppressClick = false;
cv.addEventListener('mousedown', e => { drag = {x: e.offsetX, view: {...view}, moved: false}; suppressClick = false; });
window.addEventListener('mouseup', () => { if (drag && drag.moved) suppressClick = true; drag = null; });
cv.addEventListener('mousemove', e => {
  if (!drag) return;
  const dx = e.offsetX - drag.x;
  if (Math.abs(dx) < 4 && !drag.moved) return;
  drag.moved = true;
  const span = drag.view.end - drag.view.start;
  const dMs = -dx / cv.clientWidth * span;
  view = {start: drag.view.start + dMs, end: drag.view.end + dMs};
  draw();
});
cv.addEventListener('wheel', e => {
  e.preventDefault();
  const f = e.deltaY > 0 ? 1.12 : 1/1.12;
  const W = cv.clientWidth;
  const anchor = view.start + (e.offsetX / W) * (view.end - view.start);
  view = {start: anchor - (anchor - view.start) * f,
          end:   anchor + (view.end - anchor) * f};
  draw();
}, {passive:false});

function clientToTimePrice(e){
  const W = cv.clientWidth, H = cv.clientHeight;
  const t = view.start + (e.offsetX / W) * (view.end - view.start);
  const st = visibleStats();
  const p = st.hi - (e.offsetY / H) * (st.hi - st.lo);
  return {t, p};
}
document.getElementById('exitBtn').addEventListener('click', () => setTool('exit'));
document.getElementById('buyBtn').addEventListener('click', () => setTool('buy'));
document.getElementById('sellBtn').addEventListener('click', () => setTool('sell'));
function setTool(t){
  tool = t;
  document.getElementById('buyBtn').classList.toggle('tool-active', t === 'buy');
  document.getElementById('sellBtn').classList.toggle('tool-active', t === 'sell');
  document.getElementById('exitBtn').classList.toggle('tool-active', t === 'exit');
}

// یک گوش‌دهندهٔ کلیک واحد — بدون تداخل:
//   ابزار خرید/فروش: اولین کلیک = ورود، دومین کلیک (همان جهت) = خروج و خط وصل می‌شود
//   ابزار خروج: ورودِ در انتظار را می‌بندد
cv.addEventListener('click', e => {
  if (suppressClick) { suppressClick = false; return; }
  const {t, p} = clientToTimePrice(e);
  if (tool === 'buy' || tool === 'sell'){
    if (!pending) {
      pending = {side: tool, entry_t: t, entry_p: p};
    } else if (pending.side === tool) {
      finishTrade(t, p);
      return;
    } else {
      pending = {side: tool, entry_t: t, entry_p: p};  // جهت عوض شد — ورود جدید
    }
    draw();
    return;
  }
  if (tool === 'exit') {
    finishTrade(t, p);
  }
});

function lot(){ const v = parseFloat(document.getElementById('lotInput').value); return isNaN(v) ? 0.1 : v; }
function finishTrade(exit_t, exit_p){
  if (!pending) return;
  const side = pending.side;
  const entry_t = pending.entry_t, entry_p = pending.entry_p;
  const pnl = (side === 'buy' ? 1 : -1) * (exit_p - entry_p) * 100 * lot();
  trades.push({side, entry_t, entry_p, exit_t, exit_p, pnl, lot: lot()});
  pending = null;
  renderTrades();
  setTool('none');
  draw();
}

document.getElementById('delBtn').addEventListener('click', () => {
  if (pending) { pending = null; draw(); return; }
  trades.pop(); renderTrades(); draw();
});
document.getElementById('clearBtn').addEventListener('click', () => {
  trades = []; pending = null; autoTrades = []; autoRan = false;
  renderTrades(); renderAutoTrades(); draw();
});
function fmt(t){ return new Date(t*1000).toISOString().replace('T', ' ').slice(0, 19); }
function renderTrades(){
  const el = document.getElementById('tradeList');
  if (!trades.length) { el.textContent = 'هیچ معامله‌ای ثبت نشده'; document.getElementById('totals').textContent = ''; return; }
  let tot = 0;
  el.innerHTML = trades.map((tr, i) => {
    tot += tr.pnl;
    const cls = tr.side === 'buy' ? 'buy' : 'selltx';
    const sideFa = tr.side === 'buy' ? 'خرید' : 'فروش';
    return `<div class="trade"><div class="${cls}">${i+1}) ${sideFa} @ ${tr.entry_p.toFixed(2)} → ${tr.exit_p.toFixed(2)}</div>
      <div style="color:#8b949e">${fmt(tr.entry_t)} → ${fmt(tr.exit_t)} · ${(tr.exit_t-tr.entry_t).toFixed(0)}ث · ${(tr.pnl>=0?'+':'')}${tr.pnl.toFixed(2)}$</div></div>`;
  }).join('');
  const t2 = document.getElementById('totals');
  t2.textContent = `مجموع: ${(tot>=0?'+':'')}${tot.toFixed(2)}$ از ${trades.length} معامله`;
  t2.style.color = tot >= 0 ? '#3fb950' : '#f85149';
}
document.getElementById('copyBtn').addEventListener('click', async () => {
  const out = {symbol, lot: lot(), count: trades.length,
    total_pnl_usd: +(trades.reduce((a,t) => a + t.pnl, 0)).toFixed(2),
    trades: trades.map(t => ({side: t.side, lot: t.lot,
      entry_ts: +t.entry_t.toFixed(3), entry_utc: fmt(t.entry_t), entry: t.entry_p,
      exit_ts: +t.exit_t.toFixed(3), exit_utc: fmt(t.exit_t), exit: t.exit_p,
      pnl_usd: +t.pnl.toFixed(2), hold_sec: +(t.exit_t - t.entry_t).toFixed(1)}))};
  try {
    await navigator.clipboard.writeText(JSON.stringify(out, null, 2));
    document.getElementById('copyBtn').textContent = 'کپی شد ✓';
    setTimeout(() => document.getElementById('copyBtn').textContent = 'کپی JSON معاملات', 1500);
  } catch(err) {
    const ta = document.createElement('textarea');
    ta.value = JSON.stringify(out, null, 2); document.body.appendChild(ta);
    ta.select(); document.execCommand('copy'); document.body.removeChild(ta);
  }
});
document.getElementById('pngBtn').addEventListener('click', () => {
  const a = document.createElement('a');
  a.download = symbol + '.png'; a.href = cv.toDataURL('image/png'); a.click();
});

// ---------- پیست داده ----------
function isTimeToken(s){
  return /^\d{1,2}:\d{2}(:\d{2})?\s?(AM|PM|am|pm)?$/.test((s || '').trim());
}
function parsePasted(text){
  const lines = text.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
  const barsOut = [], ticksOut = [];
  const splitCsv = s => {
    const out = []; let cur = '', inQ = false;
    for (const ch of s){
      if (ch === '"') { inQ = !inQ; continue; }
      if (ch === ',' && !inQ) { out.push(cur.trim()); cur = ''; continue; }
      cur += ch;
    }
    out.push(cur.trim());
    return out;
  };
  for (const line of lines){
    if (line.startsWith('{')) {
      try {
        const o = JSON.parse(line);
        const ts = Number(o.ts ?? o.time ?? o.t);
        if (!isFinite(ts)) continue;
        const t = ts > 1e12 ? ts/1000 : ts;
        let mid = NaN;
        if (o.bid !== undefined && o.ask !== undefined) mid = (Number(o.bid)+Number(o.ask))/2;
        else if (o.bid !== undefined) mid = Number(o.bid);
        else if (o.price !== undefined) mid = Number(o.price);
        else if (o.last !== undefined) mid = Number(o.last);
        else if (o.mid !== undefined) mid = Number(o.mid);
        if (isFinite(mid)) ticksOut.push({t, mid, bid: Number(o.bid ?? mid), ask: Number(o.ask ?? mid)});
      } catch(_) {}
      continue;
    }
    const f = splitCsv(line);
    if (/^[a-zA-Z_]/.test(f[0])) continue;       // هدر
    const nums = f.map(Number);
    // شکل پایه: ts,datetime,o,h,l,c  (یا  ts,o,h,l,c)
    if (f.length >= 6 && isFinite(nums[0])) {
      // آیا ستون ۱ عددی است یا تاریخ؟
      if (!isFinite(nums[1])) {
        // ts,date,time,o,h,l,c  |  ts,datetime,o,h,l,c
        if (f.length >= 7 && isTimeToken(f[2]) && isFinite(nums[3])) {
          barsOut.push({t: nums[0], o: nums[3], h: nums[4], l: nums[5], c: nums[6]});
        } else if (isFinite(nums[2])) {
          barsOut.push({t: nums[0], o: nums[2], h: nums[3], l: nums[4], c: nums[5]});
        }
      } else {
        barsOut.push({t: nums[0], o: nums[1], h: nums[2], l: nums[3], c: nums[4]});
      }
      continue;
    }
    // شکل: datetime,o,h,l,c
    const d = Date.parse(f[0].replace(/\./g, '-').replace(' ', 'T') + (f[0].includes(':') ? '' : ':00'));
    if (isFinite(d) && f.length >= 5) {
      const t = d / 1000;
      const o = Number(f[1]), h = Number(f[2]), l = Number(f[3]), c = Number(f[4]);
      if (isFinite(o) && isFinite(h) && isFinite(l) && isFinite(c))
        barsOut.push({t, o, h, l, c});
    }
  }
  barsOut.sort((a, b) => a.t - b.t);
  ticksOut.sort((a, b) => a.t - b.t);
  if (barsOut.length) return {mode: 'bars', rows: barsOut.map(b => [b.t, '', b.o, b.h, b.l, b.c])};
  if (ticksOut.length) return {mode: 'ticks', rows: ticksOut.map(t => [t.t, t.bid, t.ask])};
  return null;
}
document.getElementById('pasteBtn').addEventListener('click', () => {
  const text = document.getElementById('pasteBox').value;
  const parsed = parsePasted(text);
  if (!parsed) { alert('چیزی برای نمایش پیدا نشد. فرمت: ts,datetime,o,h,l,c  یا {"ts":…,"bid":…,"ask":…}'); return; }
  setData(parsed, symbol);
});
document.getElementById('resetDemoBtn').addEventListener('click', () => {
  setData({mode: 'bars', rows: DEMO}, 'XAUUSD_i');
});

// ---------- boot ----------
const DEMO_API = {mode: 'bars', rows: DEMO, symbol: 'XAUUSD_i'};
resize();
setTool('buy');
fetch('/api/data').then(r => (r.ok ? r.json() : DEMO_API))
  .then(p => setData(p, p.symbol || 'XAUUSD_i'))
  .catch(() => setData(DEMO_API, 'XAUUSD_i'));
</script>
</body>
</html>
"""

def load_bars(path: Path):
    import csv
    rows = []
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as fh:
        rd = csv.reader(fh)
        for row in rd:
            if not row:
                continue
            line = [x.strip() for x in row]
            if not line:
                continue
            if not line[0][0].isdigit():
                continue
            try:
                ts = float(line[0])
                # ts,date,time,o,h,l,c  |  ts,datetime,o,h,l,c  |  ts,o,h,l,c
                if not _is_num(line[1]):
                    if len(line) >= 7 and _is_time(line[2]):
                        o, h, l, c = (float(line[3]), float(line[4]), float(line[5]), float(line[6]))
                    else:
                        o, h, l, c = (float(line[2]), float(line[3]), float(line[4]), float(line[5]))
                else:
                    o, h, l, c = (float(line[1]), float(line[2]), float(line[3]), float(line[4]))
                rows.append([ts, "", o, h, l, c])
            except Exception:
                continue
    return rows


def _is_time(s: str) -> bool:
    import re
    return bool(re.match(r"^\d{1,2}:\d{2}(:\d{2})?\s?(AM|PM|am|pm)?$", s.strip()))


def _is_num(s: str) -> bool:
    try:
        float(s)
        return True
    except Exception:
        return False


def load_ticks(path: Path):
    import gzip
    opener = gzip.open if str(path).endswith(".gz") else open
    rows = []
    with opener(path, "rt", encoding="utf-8", errors="replace") as fh:  # type: ignore[arg-type]
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
                ts = o.get("ts", o.get("t"))
                if ts is None:
                    continue
                ts = float(ts)
                if ts > 1e12:
                    ts /= 1000.0
                bid = o.get("bid", o.get("b"))
                ask = o.get("ask", o.get("a"))
                if bid is None and ask is None:
                    continue
                bid = float(bid) if bid is not None else float(ask)
                ask = float(ask) if ask is not None else bid
                rows.append([ts, bid, ask])
            except Exception:
                continue
    rows.sort(key=lambda r: r[0])
    return rows


def make_page():
    return PAGE.replace("__DEMO_JSON__", json.dumps(DEMO))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--csv", default="")
    ap.add_argument("--ticks", default="")
    ap.add_argument("--port", type=int, default=8801)
    ap.add_argument("--symbol", default="XAUUSD_i")
    a = ap.parse_args(argv)

    if a.csv and a.ticks:
        print("فقط یکی از --csv و --ticks را بده.")
        return 2

    global payload_cache
    if a.csv:
        p = Path(a.csv).expanduser()
        rows = load_bars(p)
        payload_cache = {"mode": "bars", "rows": rows, "symbol": a.symbol}
        print(f"CSV: {len(rows):,} کندل از {p}")
    elif a.ticks:
        p = Path(a.ticks).expanduser()
        rows = load_ticks(p)
        payload_cache = {"mode": "ticks", "rows": rows, "symbol": a.symbol}
        print(f"JSONL تیک: {len(rows):,} تیک از {p}")
    else:
        payload_cache = {"mode": "bars", "rows": DEMO, "symbol": a.symbol}
        print("دادهٔ نمونه (۲۰۲۶-۱۲-۰۴ ۱۳:۱۶–۱۳:۴۶) نمایش داده می‌شود.")

    page = make_page().encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, ctype, body: bytes):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/" or path == "/index.html":
                self._send(200, "text/html; charset=utf-8", page)
            elif path == "/api/data":
                body = json.dumps(payload_cache).encode("utf-8")
                self._send(200, "application/json; charset=utf-8", body)
            else:
                self._send(404, "text/plain; charset=utf-8", b"not found")

        def log_message(self, fmt, *args):
            return

    print(f"ترید مارک استودیو روی http://127.0.0.1:{a.port}  (Ctrl+C برای خروج)")
    print("هیچ سفارشی فرستاده نمی‌شود. ORDERS=0.")
    ThreadingHTTPServer(("127.0.0.1", a.port), Handler).serve_forever()
    return 0


payload_cache: dict = {}

if __name__ == "__main__":
    raise SystemExit(main())
