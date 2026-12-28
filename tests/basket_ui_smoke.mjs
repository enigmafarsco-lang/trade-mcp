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
    window.HTMLCanvasElement.prototype.getContext = () => new Proxy({}, {
      get: (t, k) => {
        if (k === 'canvas') return { width: 800, height: 400 };
        if (k === 'measureText') return () => ({ width: 10 });
        if (k === 'createLinearGradient') return () => ({ addColorStop() {} });
        if (k === 'getImageData') return () => ({ data: new Uint8ClampedArray(4) });
        return () => {};
      },
      set: () => true,
    });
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
console.log('JS errors:', errors.length ? errors.slice(0, 5) : 'none');
process.exit(0);
