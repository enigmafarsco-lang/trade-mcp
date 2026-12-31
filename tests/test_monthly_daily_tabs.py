"""تب‌های «ماه به ماه» و «ماهانه / روزانه» (R45).

منطق خالصِ تقسیم ماه/روز در HTML است؛ همان بلوک را در node اجرا می‌کنیم و
با دادهٔ ساختگی می‌سنجیم: ملاک = لحظهٔ بسته‌شدن معامله، معاملهٔ باز در ماه قبل حساب نشود،
جمع ماه‌ها = خالص کل.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

HTML_PATH = Path(__file__).resolve().parents[1] / "src/trade_mcp/web/candle_replay.html"

NODE_SCRIPT = r"""
const fs = require('node:fs');
const html = fs.readFileSync(process.env.HTML_PATH, 'utf8');
const start = html.indexOf('/* ================= تب‌های');
const end = html.indexOf('/* ---- نمودار کندلی استودیو');
if (start < 0 || end < 0) { console.error('block-not-found'); process.exit(3); }
const block = html.slice(start, end);

const _jFmt = new Intl.DateTimeFormat('en-u-ca-persian', {timeZone: 'UTC', year: 'numeric', month: '2-digit', day: '2-digit'});
function jalaliYMD(ts) {
  const p = _jFmt.formatToParts(new Date(Number(ts) * 1000));
  const g = t => { const x = p.find(q => q.type === t); return x ? x.value : ''; };
  return {y: g('year'), m: g('month'), d: g('day')};
}
const _faNum = v => String(v).replace(/[0-9]/g, d => '۰۱۲۳۴۵۶۷۸۹'[+d]);
function fmt(n, d) { return Number.isFinite(Number(n)) ? Number(n).toFixed(d === undefined ? 2 : d) : '—'; }
const sign = v => (v >= 0 ? '+' : '') + fmt(v, 2);
const PPU = 5;
function usdNum(p) { return Number(p || 0) * PPU; }
const SC = {data: null};

eval(block);

// ۰۶: دو معامله که هر دو در ۰۶ بسته می‌شوند · یکی در ۰۷ بسته می‌شود (باز شده در ۰۶)
const D = (y, m, d, h) => Date.UTC(y, m - 1, d, h || 0) / 1000;
const trades = [
  {entry_ts: D(2026, 6, 1, 8),  exit_ts: D(2026, 6, 1, 10), points: 10, r: 1.0},   // ۰۶
  {entry_ts: D(2026, 6, 2, 9),  exit_ts: D(2026, 6, 2, 11), points: -4, r: -0.4},  // ۰۶
  {entry_ts: D(2026, 6, 5, 9),  exit_ts: D(2026, 7, 2, 12), points: 6,  r: 0.6},   // ۰۷ (بسته‌شدن)
  {entry_ts: D(2026, 7, 3, 9),  exit_ts: D(2026, 7, 3, 13), points: 20, r: 2.0},   // ۰۷
  {entry_ts: D(2026, 7, 4, 9),  exit_ts: null,              points: -99, r: -9.9}, // باز ⇒ نادیده
];
SC.data = {trades};
const months = _scMonthModel();
const out = {
  keys: months.map(m => m.key),
  aggs: months.map(m => ({n: m.agg.n, net: m.agg.net, wins: m.agg.wins, days: m.days.length})),
  dayKeys: months.map(m => m.days.map(d => d.key)),
  dayNets: months.map(m => m.days.map(d => d.agg.net)),
  total: months.reduce((a, m) => a + m.agg.net, 0),
  allNet: trades.filter(t => t.exit_ts).reduce((a, t) => a + t.points, 0),
  label: months.map(m => _scMonthName(m)),
  aggOne: _scAgg([{t: {points: 10, r: 1}}, {t: {points: -4, r: -1}}]),
  gapDays: months.map(m => m.days.filter(d => !d.items.length).map(d => d.key)),
  gapDiffs: months.map(m => m.days.reduce((a, d) => a + d.agg.net, 0) - m.agg.net),
  gapTest: (() => {
    SC.data = {trades: [
      {entry_ts: D(2026, 6, 1, 8), exit_ts: D(2026, 6, 1, 9), points: 3, r: 0.3},
      {entry_ts: D(2026, 6, 4, 8), exit_ts: D(2026, 6, 4, 9), points: -2, r: -0.2},
    ]};
    const m = _scMonthModel()[0];
    return {days: m.days.map(d => d.key), nets: m.days.map(d => d.agg.net), sum: m.days.reduce((a, d) => a + d.agg.net, 0), month: m.agg.net};
  })(),
};
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def result() -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node unavailable")
    proc = subprocess.run(
        [node, "-e", NODE_SCRIPT],
        capture_output=True,
        text=True,
        env={"HTML_PATH": str(HTML_PATH), "PATH": "/usr/bin:/bin:/usr/local/bin"},
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr[:2000]
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_months_are_split_by_close_time(result: dict) -> None:
    # ۰۶ دو معامله · ۰۷ دو معامله (آن یکی که در ۰۶ باز شد ولی در ۰۷ بسته شد، در ۰۷ حساب می‌شود)
    assert result["keys"] == ["1405-03", "1405-04"]
    assert [a["n"] for a in result["aggs"]] == [2, 2]
    assert [a["net"] for a in result["aggs"]] == [6, 26]


def test_open_trade_is_never_booked(result: dict) -> None:
    assert result["total"] == result["allNet"] == 32   # ۹۹ امتیاز معاملهٔ باز هیچ‌جا نیست


def test_daily_rows_start_at_first_day_and_cover_the_month(result: dict) -> None:
    assert result["dayKeys"][0] == ["1405-03-11", "1405-03-12"]   # ۱۱ و ۱۲ خرداد
    assert result["dayNets"][0] == [10, -4]
    assert result["dayKeys"][1] == ["1405-04-11", "1405-04-12"]   # ۱۱ و ۱۲ تیر
    assert result["dayNets"][1] == [6, 20]


def test_days_without_trades_are_kept_as_a_continuous_row(result: dict) -> None:
    g = result["gapTest"]
    # ۱۱ خرداد و ۱۴ خرداد معامله دارند ⇒ ۱۲ و ۱۳ هم در جدول می‌آیند (با صفر)
    assert g["days"] == ["1405-03-11", "1405-03-12", "1405-03-13", "1405-03-14"]
    assert g["nets"] == [3, 0, 0, -2]
    assert g["sum"] == g["month"] == 1


def test_daily_rows_add_up_to_the_month(result: dict) -> None:
    assert result["gapDiffs"] == [0, 0]


def test_month_label_uses_persian_month_name(result: dict) -> None:
    assert result["label"] == ["خرداد ۱۴۰۵", "تیر ۱۴۰۵"]


def test_agg_computes_win_rate_and_gross(result: dict) -> None:
    a = result["aggOne"]
    assert a["n"] == 2 and a["wins"] == 1 and a["net"] == 6
    assert a["gp"] == 10 and a["gl"] == -4 and a["pf"] == pytest.approx(2.5)
    assert a["win"] == pytest.approx(50.0)


def test_html_has_the_three_tabs_and_the_close_time_note() -> None:
    html = HTML_PATH.read_text(encoding="utf-8")
    for tab in ('data-sctab="all">کل ماه', 'data-sctab="month">ماه به ماه', 'data-sctab="daily">ماهانه / روزانه'):
        assert tab in html
    assert "ملاک تقسیم ماه و روز: <b>لحظهٔ بسته‌شدن معامله</b>" in html
    assert 'id="scMonthTabs"' in html and 'id="scDailyTabs"' in html
    assert "function renderScTabs()" in html and "function _scMonthModel()" in html
