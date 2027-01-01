"""Reconcile headline, row, day and month statistics on one closed-trade population."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from trade_mcp import scalp_basket as sb
from trade_mcp import scalp_motor as sm

ROOT = Path(__file__).resolve().parents[1]
HTML_PATH = ROOT / "src/trade_mcp/web/candle_replay.html"


def _row(points: float, usd: float, exit_ts: int | None, **extra) -> dict:
    row = {
        "points": points,
        "net_usd": usd,
        "exit_ts": exit_ts,
        "entry_ts": (exit_ts or 0) - 120,
        "side": "long",
        "reason": "target",
        "hour_utc": 8,
        "bars": 1,
        "r": 1.0 if points > 0 else (-1.0 if points < 0 else 0.0),
    }
    row.update(extra)
    return row


def test_summary_and_groups_use_the_same_closed_dollar_rows() -> None:
    rows = [
        _row(10, 9.5, 200),
        _row(-4, -4.2, 300, side="short", reason="stop", hour_utc=9),
        _row(0, 0.0, 400, hour_utc=10, r=0.0),
        _row(100, 100.0, None, open=True, reason="data_end"),
        _row(50, 50.0, 500, open=True, reason="open_end"),
    ]
    summary = sm.summarize(rows, ppu=2)
    assert summary["trades"] == 3
    assert (summary["wins"], summary["losses"], summary["breakeven"]) == (1, 1, 1)
    assert summary["net_points"] == pytest.approx(6.0)
    assert summary["net_usd"] == pytest.approx(5.3)
    assert summary["gross_profit_usd"] == pytest.approx(9.5)
    assert summary["gross_loss_usd"] == pytest.approx(4.2)

    for groups in (
        sm.by_hour(rows, ppu=2),
        sm.by_reason(rows, ppu=2),
        sm.by_side(rows, ppu=2),
    ):
        assert sum(group["trades"] for group in groups) == summary["trades"]
        assert round(sum(group["net_usd"] for group in groups), 2) == summary["net_usd"]
    assert "open_end" not in {group["key"] for group in sm.by_reason(rows)}


def test_basket_summary_excludes_flagged_open_rows_and_counts_breakeven() -> None:
    def basket(usd: float, reason: str = "colour", open_flag: bool = False) -> dict:
        return {
            "usd": usd, "reason": reason, "open": open_flag, "n_legs": 2,
            "lots_total": 0.2, "bars": 3, "spread_usd": 1.0, "gross_usd": usd + 1.0,
        }

    rows = [basket(120), basket(-40), basket(0), basket(999, open_flag=True), basket(888, "open_end")]
    summary = sb.basket_summary({"baskets": rows})
    assert summary["baskets"] == 3
    assert summary["baskets_all"] == 5
    assert summary["open_baskets"] == 2
    assert summary["net_usd"] == pytest.approx(80.0)
    assert summary["open_usd"] == pytest.approx(1887.0)
    assert (summary["wins"], summary["losses"], summary["breakeven"]) == (1, 1, 1)
    assert summary["win_rate"] == pytest.approx(100 / 3, rel=0.01)
    assert "open_end" not in summary["by_reason"]


def test_closed_guard_rejects_missing_or_invalid_exit_timestamps() -> None:
    assert sm.is_closed_trade(_row(1.0, 2.0, 200))
    assert not sm.is_closed_trade(_row(1.0, 2.0, None))
    assert not sm.is_closed_trade(_row(1.0, 2.0, 0))
    assert not sm.is_closed_trade(_row(1.0, 2.0, 200, open=True))


def test_basket_block_has_no_400_row_cap_and_summary_uses_the_same_closed_rows() -> None:
    def basket(i: int, open_flag: bool = False) -> dict:
        return {
            "entry_ts": 1_700_000_000 + i * 120,
            "exit_ts": None if open_flag else 1_700_000_000 + i * 120 + 120,
            "side": "long", "n_legs": 1, "lots_total": 0.07,
            "usd": 999.0 if open_flag else 1.0,
            "spread_usd": 0.0, "gross_usd": 1.0, "reason": "open_end" if open_flag else "colour",
            "bars": 1, "crossed": False, "open": open_flag, "legs": [],
        }

    rows = [basket(i) for i in range(401)] + [basket(401, open_flag=True)]
    block = sb.basket_block({"baskets": rows}, sb.BasketOpts())
    assert block["total"] == 402 and block["shown"] == 402
    closed = [row for row in block["baskets"] if sm.is_closed_trade(row)]
    assert len(closed) == 401
    summary = sb.basket_summary({"baskets": rows})
    assert summary["baskets"] == 401 and summary["open_baskets"] == 1
    assert summary["net_usd"] == pytest.approx(401.0)


def test_tail_legs_expose_the_same_net_usd_used_by_the_summary() -> None:
    base = _row(1, 1.0, 200, lot=0.01, sl=None, tp=None)
    res = {"trades": [base], "leg": [1]}
    pairs = {"pairs": [{
        "reason": "pair_profit",
        "legs": [
            {"role": "اصل", "trade_index": 0, "usd": 2.0, "lot": 0.01,
             "entry_ts": 100, "exit_ts": 300, "entry": 100.0, "exit": 102.0, "side": "long"},
            {"role": "زوج", "usd": 3.0, "lot": 0.02,
             "entry_ts": 100, "exit_ts": 300, "entry": 100.0, "exit": 101.5, "side": "short"},
        ],
    }]}
    opts = sm.ScalpOpts(lot=0.01, usd_per_price_unit=1.0, seconds=120)
    merged = sm.merge_tail_pairs(res, pairs, opts, keep_engine_exit=False)
    assert len(merged["trades"]) == 2
    assert all(row.get("net_usd") is not None for row in merged["trades"])
    assert round(sum(row["net_usd"] for row in merged["trades"]), 2) == merged["summary"]["net_usd"]
    assert merged["summary"]["net_usd"] == pytest.approx(5.0)


NODE_SCRIPT = r"""
const fs = require('node:fs');
const html = fs.readFileSync(process.env.HTML_PATH, 'utf8');
const start = html.indexOf('/* ================= تب‌های');
const end = html.indexOf('/* ---- نمودار کندلی استودیو');
if (start < 0 || end < 0) throw Error('aggregation block not found');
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
const SC = {data: null};
let PPU = 5;
function usdNum(p) { return Number(p || 0) * PPU; }
eval(block);
const D = (y, m, d, h) => Date.UTC(y, m - 1, d, h || 0) / 1000;
const trades = [
  {entry_ts: D(2026, 6, 1, 8), exit_ts: D(2026, 6, 1, 10), points: 10, net_usd: 7.5, r: 1},
  {entry_ts: D(2026, 6, 2, 9), exit_ts: D(2026, 7, 2, 12), points: -4, usd: -8, r: -0.4},
  {entry_ts: D(2026, 7, 3, 9), exit_ts: null, points: 999, net_usd: 999, open: true, r: 9},
  {entry_ts: D(2026, 7, 4, 9), exit_ts: D(2026, 7, 4, 10), points: 100, net_usd: 100, open: true, reason: 'open_end', r: 9},
];
// The top-level list is deliberately shorter: the chart list is the complete source.
SC.data = {trades: [trades[0]], chart: {trades}};
const months = _scMonthModel();
const closed = trades.filter(t => t.open !== true && t.reason !== 'open_end' && Number(t.exit_ts) > 0);
console.log(JSON.stringify({
  sourceRows: _scTradeSource(SC.data).length,
  closedRows: closed.length,
  keys: months.map(m => m.key),
  counts: months.map(m => m.agg.n),
  nets: months.map(m => m.agg.usdNet),
  daySums: months.map(m => m.days.reduce((a, d) => a + d.agg.usdNet, 0)),
  total: months.reduce((a, m) => a + m.agg.usdNet, 0),
  rowTotal: closed.reduce((a, t) => a + _scTradeUsd(t), 0),
}));
"""


def test_month_day_and_headline_use_full_chart_rows_and_recorded_dollars() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node unavailable")
    proc = subprocess.run(
        [node, "-e", NODE_SCRIPT], capture_output=True, text=True,
        env={"HTML_PATH": str(HTML_PATH), "PATH": "/usr/bin:/bin:/usr/local/bin"}, timeout=120,
    )
    assert proc.returncode == 0, proc.stderr[:2000]
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result["sourceRows"] == 4
    assert result["closedRows"] == 2
    assert result["keys"] == ["1405-03", "1405-04"]
    assert result["counts"] == [1, 1]
    assert result["nets"] == pytest.approx([7.5, -8.0])
    assert result["daySums"] == pytest.approx(result["nets"])
    assert result["total"] == pytest.approx(-0.5)
    assert result["rowTotal"] == pytest.approx(result["total"])
