// بررسیِ تطابقِ موتور کاغذیِ JS با بک‌تست پایتون — بدون DOM، فقط موتور را استخراج و اجرا می‌کند.
//   node research/waves_audit/paper_engine_check.mjs data/gold_m1_3month.csv
import fs from 'fs';

const src = fs.readFileSync(new URL('./trade_mark_studio.py', import.meta.url), 'utf8');
const m = src.match(/\/\/ ==== PAPER ENGINE START ====[\s\S]*?\/\/ ==== PAPER ENGINE END ====/);
if (!m) { console.error('engine markers not found'); process.exit(1); }
const engine = m[0];
const paperSim = new Function(engine + '\nreturn paperSim;')();

const csvPath = process.argv[2];
const lines = fs.readFileSync(csvPath, 'utf8').trim().split('\n').slice(1);
const bars = [];
for (const line of lines) {
  const f = line.split(',');
  if (f.length < 7) continue;
  const t = Number(f[0]);
  const o = Number(f[3]), h = Number(f[4]), l = Number(f[5]), c = Number(f[6]);
  if (![t, o, h, l, c].every(Number.isFinite)) continue;
  bars.push({ t, o, h, l, c });
}
bars.sort((a, b) => a.t - b.t);
console.log(`کندل‌ها: ${bars.length}`);

for (const [label, hours] of [['همهٔ ساعات', null], ['ساعت‌های مالک 13,14,15,1,2', new Set([13,14,15,1,2])]]) {
  const tr = paperSim(bars, hours);
  const sum = tr.reduce((a, x) => a + x.pnl, 0);
  const wins = tr.filter(x => x.pnl > 0).length;
  console.log(`${label}: n=${tr.length} | برد=${(100*wins/tr.length).toFixed(1)}% | جمع(ناخالص)=${sum.toFixed(2)}$`);
}
// روز خودت
const tr = paperSim(bars, new Set([13,14,15,1,2]));
const dec4 = tr.filter(x => new Date(x.entry_t*1000).toISOString().slice(0,10) === '2026-12-04');
for (const t of dec4) console.log(`2026-12-04 ${t.side} ورود=${t.entry_p.toFixed(2)} خروج=${t.exit_p.toFixed(2)} پایه=${t.legs} pnl=${t.pnl.toFixed(2)}$ ${t.reason}`);
