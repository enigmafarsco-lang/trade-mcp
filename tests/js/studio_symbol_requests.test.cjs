// Run: node --test tests/js/studio_symbol_requests.test.cjs
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const html = fs.readFileSync('src/trade_mcp/web/studio.html', 'utf8');
function source(name) {
  const start = html.search(new RegExp(`    (?:async )?function ${name}\\(`));
  assert.ok(start >= 0);
  return html.slice(start, html.indexOf('\n    }', start) + 6);
}
for (const [name, tf] of [['Candles','M5'], ['Ticks',null], ['Slope','M1']]) {
  test(`${name}: reject late, superseded and wrong-symbol responses`, async () => {
    const pending = [], painted = [];
    const ctx = vm.createContext({encodeURIComponent,
      fetch: url => new Promise(resolve => pending.push({url, resolve})),
      drawCandleChart: d => painted.push(d), drawTickChart: d => painted.push(d),
      drawSlopeChart: () => painted.push(vm.runInContext('latestSlope', ctx)),
      renderWhatif() {}, updateAccelGauge() {}, candleBodySlopes() {return [];},
    });
    vm.runInContext(`let selectedSymbol='NAS100_i', selectedTf='M5', activeView='live';
      let candleReqSeq=0, tickReqSeq=0, slopeReqSeq=0;
      let chartSelectionEpoch=0, candleAppliedSeq=0, tickAppliedSeq=0, slopeAppliedSeq=0;
      let latestCandles=null, latestTicks=null, latestSlope=null, latestPairs=[];
      ${source('fetch'+name)}`, ctx);
    const run = () => vm.runInContext(`fetch${name}()`, ctx);
    const reply = (i, symbol) => pending[i].resolve({ok:true, json:async()=>({symbol, tf, candles:[], points:[]})});
    const old = run();
    vm.runInContext("selectedSymbol='XAUUSD_i'",ctx);
    const gold = run();
    assert.match(pending[1].url, /symbol=XAUUSD_i/);
    reply(1, 'XAUUSD_i'); await gold;
    reply(0, 'NAS100_i'); await old;
    assert.deepEqual(painted.map(d=>d.symbol), ['XAUUSD_i']);
    // Same symbol polling must not let an older request replace a newer one.
    const a=run(), b=run();
    reply(3,'XAUUSD_i'); await b;
    reply(2,'XAUUSD_i'); await a;
    assert.equal(painted.length,2);
    const wrong=run(); reply(4,'NAS100_i'); await wrong;
    assert.equal(painted.length,2);
    // A slow response remains usable while the next poll is still pending.
    const slow=run(), nextPoll=run();
    reply(5,'XAUUSD_i'); await slow;
    assert.equal(painted.length,3);
    reply(6,'XAUUSD_i'); await nextPoll;
    assert.equal(painted.length,4);
    // Selection generation rejects even an A → B → A round trip.
    const obsolete=run();
    vm.runInContext('chartSelectionEpoch += 2',ctx);
    reply(7,'XAUUSD_i'); await obsolete;
    assert.equal(painted.length,4);
    if (name==='Candles') {
      const changed=run(); vm.runInContext("selectedTf='M1'",ctx);
      reply(8,'XAUUSD_i'); await changed;
      assert.equal(painted.length,4);
    }
  });
}
test('symbol click clears previous charts and refreshes all three immediately', () => {
  const calls=[];
  const ctx=vm.createContext({document:{getElementById:()=>({textContent:''})},
    drawCandleChart:d=>calls.push(['candle',d.symbol,d.candles.length]),
    drawTickChart:d=>calls.push(['tick',d.symbol,d.points.length]),
    drawSlopeChart:()=>calls.push(['slope']), updateAccelGauge(){}, resetZoom(){},
    renderSymTabs(){}, renderOpenWhatif(){},
    fetchCandles:()=>calls.push(['fetchCandles']), fetchTicks:()=>calls.push(['fetchTicks']),
    fetchSlope:()=>calls.push(['fetchSlope'])});
  vm.runInContext(`let selectedSymbol='NAS100_i', selectedTf='M1', latestState=null;
    let candleReqSeq=0,tickReqSeq=0,slopeReqSeq=0;
    let chartSelectionEpoch=0;
    let latestCandles={},latestTicks={},latestSlope={},latestPairs=[1];
    ${source('selectSymbol')}
    selectSymbol('XAUUSD_i');`,ctx);
  assert.deepEqual(calls.slice(0,2),[['candle','XAUUSD_i',0],['tick','XAUUSD_i',0]]);
  assert.deepEqual(calls.slice(-3),[['fetchCandles'],['fetchTicks'],['fetchSlope']]);
  assert.equal(vm.runInContext('latestSlope',ctx),null);
  assert.equal(vm.runInContext('candleReqSeq + tickReqSeq + slopeReqSeq',ctx),3);
});

test('MT5 clock inputs/rendering do not depend on browser timezone', () => {
  const label = '2026-12-02T01:10:15';
  const stamp = Date.parse(label+'Z')/1000;
  const elements = {offlineSymSelect:{selectedOptions:[{dataset:{lastChart:stamp}}]}, offlineFrom:{}, offlineTo:{}};
  const ctx = vm.createContext({document:{getElementById:id=>elements[id]}});
  vm.runInContext(`${source('chartDateTime')}\n${source('fmtSlopeT')}\n${source('offlineQuickRange')}`, ctx);
  assert.equal(ctx.chartDateTime(stamp), '2026-12-02 01:10:15');
  assert.equal(ctx.fmtSlopeT(stamp), '01:10');
  ctx.offlineQuickRange('24h');
  assert.equal(elements.offlineTo.value, '2026-12-02T01:11'); // upper bound is exclusive
  assert.equal(elements.offlineFrom.value, '2026-12-01T01:11');
  elements.offlineSymSelect.selectedOptions[0].dataset.lastChart = '';
  ctx.offlineQuickRange('24h');
  assert.equal(elements.offlineTo.value, ''); // unknown, not host 'now'
});

test('PAPER button queues only the displayed worker session; read-only, cancel and Gold do not post', async () => {
  const reqs = [], toasts = [];
  let confirm = false;
  const state = {multi:{active:true,worker_session_id:'test-run'}, supervisor:{read_only:false}};
  const ctx = vm.createContext({latestState:state, confirm:()=>confirm, showToast:text=>toasts.push(text),
    fetchState(){},setTimeout(){}, fetch:async(url, opts)=>{
      reqs.push([url,JSON.parse(opts.body)]);
      return {ok:true,json:async()=>({ok:true,status:'queued'})};
    }});
  vm.runInContext(source('paperCloseSymbol'),ctx);
  await ctx.paperCloseSymbol('NAS100_i');
  confirm = true;
  state.supervisor.read_only = true;
  await ctx.paperCloseSymbol('NAS100_i');
  state.supervisor.read_only = false;
  await ctx.paperCloseSymbol('XAUUSD_i');
  assert.equal(reqs.length,0);
  await ctx.paperCloseSymbol('NAS100_i');
  assert.deepEqual(reqs,[['/api/control',{action:'close_paper',symbol:'NAS100_i',worker_session_id:'test-run'}]]);
  assert.match(toasts[0],/تأیید بسته‌شدن نیست/);
});
