// Browser smoke test for the basket tab in Candle Replay Studio.
//
//   npm install jsdom            (once, in this folder or a parent)
//   bash scripts/run_spike_studio.sh &
//   node tests/basket_ui_smoke.mjs        # BASE=http://127.0.0.1:8766 by default
//
// It opens the studio in jsdom, clicks the «سبد خلاف‌روند (بهینه)» tab, turns the
// cross section on (to prove isolation), presses «معامله» and checks that the
// summary strip, trade list, monthly table and stats tab all belong to the
// basket engine.
import { JSDOM, VirtualConsole } from 'jsdom';
import fs from 'node:fs';

const BASE = process.env.BASE || 'http://127.0.0.1:8766';
const drawCalls = {};
const perCanvas = {};
const html = await (await fetch(BASE + '/')).text();
const errors = [];
const vc = new VirtualConsole();
vc.on('jsdomError', e => errors.push('jsdomError: ' + e.message));
vc.on('error', (...a) => errors.push('console.error: ' + a.join(' ')));

const dom = new JSDOM(html, {
  url: BASE + '/', runScripts: 'dangerously', pretendToBeVisual: true, virtualConsole: vc,
  beforeParse(window) {
    window.fetch = (input, init) => {
      const url = typeof input === 'string' && input.startsWith('/') ? BASE + input : input;
      return fetch(url, init);
    };
    Object.defineProperty(window.HTMLElement.prototype, 'clientWidth', { get() { return this.id === 'chart' ? 900 : 430; }, configurable: true });
    Object.defineProperty(window.HTMLElement.prototype, 'clientHeight', { get() { return this.id === 'chart' ? 430 : 260; }, configurable: true });
    window.Element.prototype.getBoundingClientRect = () => ({ left: 0, top: 0, width: 900, height: 430, right: 900, bottom: 430, x: 0, y: 0 });
    window.HTMLCanvasElement.prototype.getContext = function () {
      const cid = this.id || 'noid';
      return new Proxy({}, {
      get: (t, k) => {
        if (typeof k === 'string') { drawCalls[k] = (drawCalls[k] || 0) + 1; perCanvas[cid] = perCanvas[cid] || {}; perCanvas[cid][k] = (perCanvas[cid][k] || 0) + 1; }
        if (k === 'canvas') return { width: 800, height: 400 };
        if (k === 'measureText') return () => ({ width: 10 });
        if (k === 'createLinearGradient') return () => ({ addColorStop() {} });
        if (k === 'getImageData') return () => ({ data: new Uint8ClampedArray(4) });
        return () => {};
      },
      set: () => true,
      });
    };
    window.requestAnimationFrame = cb => setTimeout(() => cb(Date.now()), 0);
    const origDialog = window.HTMLDialogElement;
    if (origDialog) { origDialog.prototype.showModal = function () {}; origDialog.prototype.close = function () {}; }
  },
});
const { window } = dom;
const wait = ms => new Promise(r => setTimeout(r, ms));
await wait(2500);

const $ = id => window.document.getElementById(id);
const openTab = name => {
  const btn = [...window.document.querySelectorAll('.tab-btn')].find(b => b.dataset.tab === name);
  btn.onclick();
  return $(name).classList.contains('active');
};
// 1) nothing but the basket engine may be on by default
await wait(1500);  // the startup sweep runs 400ms after load
const checkedMotors = [...window.document.querySelectorAll('input[id^="mtr_"][id$="_on"]')].filter(el => el.checked);
const checkedSections = ['ctEnabled', 'ctEnabledSp', 'ctEnabledSm', 'ctEnabledCr', 'ctEnabledCf']
  .filter(id => $(id) && $(id).checked);
console.log('motors on after load:', checkedMotors.length, '| sections on after load:', checkedSections.length);
console.log('basket tab opens:', openTab('paneBasket'));
console.log('isolate default:', $('bkIsolate').checked, '| source select:', $('bkSource').value);

// 2) the reported bug: press «معامله» while on another tab with nothing enabled
console.log('spike tab opens:', openTab('paneSpike'));
$('run').onclick();
const t0 = Date.now();
while (Date.now() - t0 < 240000) {
  await wait(1000);
  const strip = $('summaryStrip').textContent || '';
  if (strip.includes('سبد خلاف‌روند') && strip.includes('PF')) break;
}
console.log('--- after معامله (took', Math.round((Date.now() - t0) / 1000), 's)');
console.log('cross still enabled:', $('ctEnabledCr').checked);
console.log('basket status:', ($('basketStatus').textContent || '').slice(0, 120));
console.log('summaryStrip:', ($('summaryStrip').textContent || '').slice(0, 240));
const rows = window.document.querySelectorAll('#tradeTable tbody tr').length;
console.log('trade table rows:', rows);
console.log('monthly rows:', window.document.querySelectorAll('#basketMonthly tbody tr').length);
console.log('stats rows:', window.document.querySelectorAll('#statsTable tbody tr').length);
console.log('stats summary:', ($('statsSummary').textContent || '').slice(0, 160));
const firstRow = window.document.querySelector('#tradeTable tbody tr');
if (firstRow) {
  firstRow.onclick();
  console.log('inspector:', ($('inspector').textContent || '').slice(0, 200));
}
// 3) the trades must also be on the charts
await wait(2500);
const q = e => { try { return window.eval(e); } catch (err) { return 'ERR ' + err.message; } };
const dbg = window.__basketDebug ? window.__basketDebug() : {};
console.log('chart bars:', dbg.bars, '| chart trades:', dbg.trades);
console.log('candle view:', q('JSON.stringify({s:view.start,n:view.count})'), '| trades in view:', q('(()=>{const s=view.start,n=view.count;return chartTrades.filter(t=>{const i=barIndexFor(t.candle_ts);return i>=s&&i<s+n}).length})()'));
console.log('canvas calls per canvas:', JSON.stringify(Object.fromEntries(Object.entries(perCanvas).map(([k, v]) => [k, { arc: v.arc || 0, fillRect: v.fillRect || 0, moveTo: v.moveTo || 0 }]))));
// mini-map: one tick per basket, always visible; a click on a tick selects that basket
console.log('minimap ticks drawn (chart fillRect count):', perCanvas.chart ? perCanvas.chart.fillRect || 0 : 0);
const g = q('JSON.stringify({x:Math.round(miniGeom.L+((barIndexFor(chartTrades[30].candle_ts)+.5)/chartBars.length)*miniGeom.pw), y:Math.round((miniGeom.y0+miniGeom.y1)/2)})');
try {
  const { x, y } = JSON.parse(g);
  $('chart').dispatchEvent(new window.MouseEvent('click', { clientX: x, clientY: y, bubbles: true }));
  const after = window.__basketDebug();
  console.log('minimap click → selected basket:', after.selected, '| view:', q('JSON.stringify({s:view.start,n:view.count})'));
} catch (e) { console.log('minimap click failed:', e.message); }
console.log('range/candle buttons enabled:', !$('selectRange').disabled && !$('pickCandle').disabled, '| labels:', $('selectRange').textContent, '/', $('pickCandle').textContent);
console.log('canvas arc() calls (trade markers):', drawCalls.arc || 0);
console.log('JS errors:', errors.length ? errors.slice(0, 5) : 'none');
process.exit(0);
