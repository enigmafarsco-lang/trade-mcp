#!/usr/bin/env python3
"""Gold replay ↔ journal match audit — how much can we trust the offline replay for XAUUSD?

Replays the gold engine on the given tick logs (default arm S_OLD = deployed
baseline; also supports any arm from audit_m1_slope_examples, e.g. CSE3_ATR6
which the live Demo was knobbed with on 2026-12-01) and one-to-one matches the
REPLAY trades against the live gold journal (gold_demo_v5_trades.jsonl — the
rows the live Studio appends for closed Demo baskets; schema = engine wave
dict + recorded_utc/symbol/venue; NO broker ticket ids).

Matching rule: same side, entry time within --tol-sec (default 300s),
greedy nearest-first, one-to-one (a replay trade is consumed by at most one
journal trade). Journal trades outside tick coverage are reported separately
and EXCLUDED from the match rate (they can never match by construction).

What it answers:
  * match rate  — shares of evaluable journal trades the replay reproduced
  * deltas      — entry/exit time (s), entry/exit price (points), pnl$ (raw and per 1.0 total_volume)
  * reason/pnl-sign agreement — how often exit_reason matches and both sides agree on win/loss
  * per-day breakdown + unmatched lists on both sides

It does NOT deploy, does NOT change any live file, does NOT place orders, and
prints no account data. Numbers are indicative, not a deployment gate — gold
remains shadow-only until the Copy Report + owner's explicit yes.

Usage (on the machine that holds the frozen logs + live journal):
    PYTHONPATH=src python3 scripts/audit_gold_replay_match.py \
        --logs-dir ~/trade-mcp-freeze-20261202/logs \
        --journal  ~/trade-mcp-live/logs/gold_demo_v5_trades.jsonl \
        --arms S_OLD,CSE3_ATR6

stdout only unless --out FILE is given. Read-only everywhere.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from audit_m1_slope_examples import discover, load_ticks, replay_symbol  # noqa: E402

UTC = timezone.utc


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%d %H:%M:%S")


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _side(v: Any) -> str:
    s = str(v or "").strip().upper()
    if s in ("0", "BUY", "LONG"):
        return "buy"
    if s in ("1", "SELL", "SHORT"):
        return "sell"
    if "BUY" in s:
        return "buy"
    if "SELL" in s:
        return "sell"
    return s.lower()


def load_journal(path: Path) -> tuple[list[dict[str, Any]], int]:
    rows: list[dict[str, Any]] = []
    bad = 0
    with path.open("r", encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                bad += 1
                continue
            if not isinstance(row, dict):
                bad += 1
                continue
            side = _side(row.get("side"))
            ts_open = _num(row.get("opened_at"))
            if ts_open is None:
                # tolerate ISO strings if the schema ever changes
                for key in ("opened_utc", "opened_at", "open_time", "entry_ts"):
                    raw = row.get(key)
                    if raw is None:
                        continue
                    try:
                        ts_open = float(raw)
                        break
                    except (TypeError, ValueError):
                        try:
                            iso = str(raw).replace("Z", "+00:00")
                            ts_open = datetime.fromisoformat(iso).timestamp()
                            break
                        except ValueError:
                            continue
            if side not in ("buy", "sell") or ts_open is None:
                bad += 1
                continue
            rec: dict[str, Any] = {
                "engine": str(row.get("engine") or row.get("engine_name") or row.get("engine_tag") or "").strip(),
                "side": side,
                "opened_at": float(ts_open),
                "entry": _num(row.get("avg_entry") if row.get("avg_entry") is not None else row.get("entry_price")),
                "exit": _num(row.get("exit_price") if row.get("exit_price") is not None else row.get("close_price")),
                "pnl": _num(row.get("net_pnl_usd") if row.get("net_pnl_usd") is not None else row.get("pnl_usd")),
                "reason": str(row.get("exit_reason") or row.get("reason") or "?"),
                "volume": _num(row.get("total_volume")),
                "wave_id": row.get("wave_id"),
                "raw_recorded_utc": row.get("recorded_utc"),
            }
            ts_close = _num(row.get("closed_at"))
            rec["closed_at"] = ts_close
            rec["hold_seconds"] = (ts_close - rec["opened_at"]) if ts_close is not None else None
            rows.append(rec)
    rows.sort(key=lambda r: r["opened_at"])
    return rows, bad


def match_trades(
    journal: list[dict[str, Any]],
    replay: list[dict[str, Any]],
    tol_sec: float,
) -> tuple[list[tuple[dict, dict, float]], list[dict], list[dict]]:
    """Greedy nearest-first one-to-one matching on (side, entry time)."""
    used: set[int] = set()
    pairs: list[tuple[dict, dict, float]] = []
    unmatched_j: list[dict] = []
    for jr in journal:
        best_i, best_dt = None, tol_sec + 1e-9
        for i, rt in enumerate(replay):
            if i in used:
                continue
            if str(rt.get("side")) != jr["side"]:
                continue
            dt = abs(float(rt.get("opened_at", 0.0)) - jr["opened_at"])
            if dt < best_dt:
                best_dt, best_i = dt, i
        if best_i is None:
            unmatched_j.append(jr)
        else:
            used.add(best_i)
            pairs.append((jr, replay[best_i], best_dt))
    unmatched_r = [rt for i, rt in enumerate(replay) if i not in used]
    return pairs, unmatched_j, unmatched_r


def _pct(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return float("nan")
    k = (len(sorted_vals) - 1) * q
    f, i = math.floor(k), math.ceil(k)
    if f == i:
        return sorted_vals[int(k)]
    return sorted_vals[f] * (i - k) + sorted_vals[i] * (k - f)


def _stats(pairs: list[tuple[dict, dict, float]]) -> dict[str, Any]:
    dt = sorted(p[2] for p in pairs)
    d_entry_px, d_exit_px, d_pnl, d_pnl_norm, reason_hits, sign_hits = [], [], [], [], 0, 0
    for jr, rt, _ in pairs:
        if jr["entry"] is not None and rt.get("avg_entry") is not None:
            d_entry_px.append(abs(float(rt["avg_entry"]) - jr["entry"]))
        if jr["exit"] is not None and rt.get("exit_price") is not None:
            d_exit_px.append(abs(float(rt["exit_price"]) - jr["exit"]))
        if jr["pnl"] is not None and rt.get("net_pnl_usd") is not None:
            d_pnl.append(float(rt["net_pnl_usd"]) - jr["pnl"])
            rv = _num(rt.get("total_volume"))
            if rv and rv > 0:
                d_pnl_norm.append(float(rt["net_pnl_usd"]) / rv - jr["pnl"] / (jr["volume"] or rv))
        if str(rt.get("exit_reason")) == str(jr["reason"]):
            reason_hits += 1
        if (jr["pnl"] is not None and rt.get("net_pnl_usd") is not None
                and (float(rt["net_pnl_usd"]) >= 0) == (jr["pnl"] >= 0)):
            sign_hits += 1
    d_entry_px.sort(); d_exit_px.sort(); d_pnl.sort(); d_pnl_norm.sort()

    def _med_p90(v: list[float]) -> tuple[float, float]:
        if not v:
            return (float("nan"), float("nan"))
        return (_pct(v, 0.5), _pct(v, 0.9))

    m_dt, p90_dt = _med_p90(dt)
    m_ep, p90_ep = _med_p90(d_entry_px)
    m_xp, p90_xp = _med_p90(d_exit_px)
    return {
        "n": len(pairs),
        "entry_time_s": (m_dt, p90_dt),
        "entry_px_abs": (m_ep, p90_ep),
        "exit_px_abs": (m_xp, p90_xp),
        "pnl_delta_abs_median": (abs(_pct(d_pnl, 0.5)) if d_pnl else float("nan")),
        "pnl_delta_abs_p90": (abs(_pct(d_pnl, 0.9)) if d_pnl else float("nan")),
        "pnl_norm_delta_abs_median": (abs(_pct(d_pnl_norm, 0.5)) if d_pnl_norm else float("nan")),
        "reason_agreement": (reason_hits / len(pairs)) if pairs else float("nan"),
        "pnl_sign_agreement": (sign_hits / len(pairs)) if pairs else float("nan"),
        "sum_journal_pnl": sum(jr["pnl"] for jr, _, _ in pairs if jr["pnl"] is not None),
        "sum_replay_pnl": sum(float(rt["net_pnl_usd"]) for _, rt, _ in pairs if rt.get("net_pnl_usd") is not None),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Gold replay↔journal match audit (read-only).")
    ap.add_argument("--logs-dir", nargs="+", required=True,
                    help="پوشه(های) لاگ حاوی تیک‌های طلا (مثلاً فریز: ~/trade-mcp-freeze-20261202/logs)")
    ap.add_argument("--journal", required=True, type=Path,
                    help="مسیر gold_demo_v5_trades.jsonl (فقط خوانده می‌شود)")
    ap.add_argument("--arms", default="S_OLD,CSE3_ATR6",
                    help="armهای ریپلی جدا با کاما (پیش‌فرض: S_OLD (رفتار پایه) و CSE3_ATR6 (knobهای لایو))")
    ap.add_argument("--symbol", default="XAUUSD_i")
    ap.add_argument("--risk-mult", type=float, default=1.0)
    ap.add_argument("--tol-sec", type=float, default=300.0,
                    help="حداکثر اختلاف زمان ورود برای قبول تطابق (پیش‌فرض ۳۰۰ ثانیه)")
    ap.add_argument("--engine", default="",
                    help="فقط ردیف‌های ژورنال با این engine را بشمار (مثلاً M5_EMA_PULLBACK_PRO برای حذف خروج‌های V5 که ریپلی نمی‌سازد)؛ خالی = همه")
    ap.add_argument("--all-replay-unmatched", action="store_true",
                    help="همهٔ معاملات بدون‌متناظر ریپلی را لیست کن (پیش‌فرض: فقط پنجرهٔ ژورنال؛ قبل از آن در ژورنال وجود ندارد)")
    ap.add_argument("--out", type=Path, default=None, help="نوشتن گزارش در فایل (پیش‌فرض: stdout)")
    args = ap.parse_args(argv)

    out_lines: list[str] = []

    def log(s: str = "") -> None:
        out_lines.append(s)
        print(s)

    logs_dirs = [Path(d) for d in args.logs_dir]
    files = discover(logs_dirs, args.symbol)
    log(f"=== Gold replay↔journal match audit — {args.symbol} ===")
    log(f"tick files: {len(files)}")
    for f in files:
        log(f"    - {f.name}  ({f.stat().st_size/1e6:.1f} MB)")
    if not files:
        log("هیچ فایل تیکی پیدا نشد — چیزی برای اندازه‌گیری نیست.")
        _flush(args.out, out_lines)
        return 2

    ticks = load_ticks(files)
    if not ticks:
        log("فایل‌ها پیدا شدند ولی هیچ تیک معتبری در آنها نیست.")
        _flush(args.out, out_lines)
        return 2
    cov_lo, cov_hi = ticks[0][0], ticks[-1][0]
    log(f"coverage: {_iso(cov_lo)} → {_iso(cov_hi)} UTC  ({len(ticks):,} تیک ادغام‌شده)")

    if not args.journal.is_file():
        log(f"ژورنال پیدا نشد: {args.journal}")
        _flush(args.out, out_lines)
        return 2
    journal, bad = load_journal(args.journal)
    log(f"journal trades: {len(journal)}  (ردیف‌های نامعتبر/بدون timestamp: {bad})")

    in_cov = [r for r in journal if cov_lo - 86400 <= r["opened_at"] <= cov_hi + 86400]
    out_cov = [r for r in journal if not (cov_lo - 86400 <= r["opened_at"] <= cov_hi + 86400)]
    if out_cov:
        log(f"خارج از پوشش فریز: {len(out_cov)} معامله (در match rate شمرده نمی‌شوند):")
        for r in out_cov:
            log(f"    {_iso(r['opened_at'])}  {r['side'].upper():4s}  wave {r.get('wave_id')}")

    engine_filter = args.engine.strip()
    if engine_filter:
        want = engine_filter.lower()
        kept = [r for r in in_cov if str(r.get("engine", "")).lower() == want]
        skipped = [r for r in in_cov if str(r.get("engine", "")).lower() != want]
        from collections import Counter
        ecnt = Counter((r.get("engine") or "<missing>") for r in skipped)
        log(f"فیلتر engine == {engine_filter}: {len(kept)} از {len(in_cov)} ردیف نگه داشته شد؛ {len(skipped)} کنار گذاشته شدند (شامل خروج‌های V5/موتورهای دیگر که ریپلی نمی‌سازد)")
        if ecnt:
            log("  تفکیک ردیف‌های کنارگذاشته‌شده بر حسب engine: " + ", ".join(f"{k}={v}" for k, v in sorted(ecnt.items())))
        in_cov = kept

    days = sorted({datetime.fromtimestamp(r["opened_at"], tz=UTC).strftime("%Y-%m-%d") for r in in_cov})
    log(f"روزهای ژورنال در پوشش: {', '.join(days) if days else '—'}")
    log(f"تلرانس تطابق: ±{args.tol_sec:.0f}s روی زمان ورود، side یکسان، یک‌به‌یک greedy")
    log("")

    for arm in [a.strip() for a in args.arms.split(",") if a.strip()]:
        log("=" * 100)
        log(f"arm = {arm}")
        log("=" * 100)
        res = replay_symbol(args.symbol, files, arm, args.risk_mult)
        replay = res["trades"]
        log(f"replay trades: {len(replay)}  | per_day: " +
            " ".join(f"{d}:{v:+.2f}" for d, v in sorted(res["per_day"].items())) +
            f"  TOTAL {res['total']:+.2f}$")

        pairs, unmatched_j, unmatched_r = match_trades(in_cov, replay, args.tol_sec)
        st = _stats(pairs)
        log(f"قابل‌ارزیابی (داخل پوشش): {len(in_cov)}  | matched: {st['n']}  | "
            f"match rate: {(st['n']/len(in_cov)*100 if in_cov else float('nan')):.1f}%")
        if st["n"]:
            m_dt, p90_dt = st["entry_time_s"]
            m_ep, p90_ep = st["entry_px_abs"]
            m_xp, p90_xp = st["exit_px_abs"]
            log(f"  Δentry time:  median {m_dt:6.1f}s   p90 {p90_dt:6.1f}s")
            log(f"  Δentry price: median {m_ep:6.2f}pt  p90 {p90_ep:6.2f}pt")
            log(f"  Δexit  price: median {m_xp:6.2f}pt  p90 {p90_xp:6.2f}pt")
            log(f"  Δpnl$:        |median| {st['pnl_delta_abs_median']:.2f}   |p90| {st['pnl_delta_abs_p90']:.2f}")
            log(f"  Δpnl$/lot:    |median| {st['pnl_norm_delta_abs_median']:.2f}")
            log(f"  exit_reason agreement: {st['reason_agreement']*100:.0f}%   pnl-sign agreement: {st['pnl_sign_agreement']*100:.0f}%")
            log(f"  Σpnl journal(matched): {st['sum_journal_pnl']:+.2f}$   Σpnl replay(matched): {st['sum_replay_pnl']:+.2f}$")
        if unmatched_j:
            log(f"  ژورنالِ بدونِ متناظر ({len(unmatched_j)}):")
            for r in unmatched_j:
                log(f"      {_iso(r['opened_at'])}  {r['side'].upper():4s}  entry {r['entry']}  pnl {r['pnl']}$  reason {r['reason']}")
        if unmatched_r:
            if not args.all_replay_unmatched and in_cov:
                j_lo = min(r["opened_at"] for r in in_cov)
                j_hi = max(r["opened_at"] for r in in_cov)
                lo_d = datetime.fromtimestamp(j_lo, tz=UTC).strftime("%Y-%m-%d")
                hi_d = datetime.fromtimestamp(j_hi, tz=UTC).strftime("%Y-%m-%d")
                shown = [t for t in unmatched_r
                         if lo_d <= datetime.fromtimestamp(float(t["opened_at"]), tz=UTC).strftime("%Y-%m-%d") <= hi_d]
                log(f"  ریپلیِ بدونِ متناظر (فقط در پنجرهٔ ژورنال {lo_d}→{hi_d}): {len(shown)}   ((خارج از پنجره: {len(unmatched_r) - len(shown)} — قبل از شروع ژورنال؛ گزارش نشد))")
                unmatched_r = shown
            else:
                log(f"  ریپلیِ بدونِ متناظر ({len(unmatched_r)}):")
            for t in unmatched_r:
                log(f"      {_iso(t['opened_at'])}  {str(t.get('side')).upper():4s}  entry {t.get('avg_entry')}  pnl {t.get('net_pnl_usd')}$  reason {t.get('exit_reason')}")
        log("")

    log("-" * 100)
    log("تفسیر: اگر match rate بالا (≈≥۸۰٪) و |Δentry time| کوچک (≈≤۵ دقیقه) بود، ریپلی می‌تواند")
    log("با احتیاط برای A/B طلا استفاده شود؛ در غیر این صورت طلا فقط با shadow + Copy Report قابل‌قضاوت است.")
    log("این ابزار هیچ چیزی deploy نمی‌کند و گیت‌ها سرجایشان‌اند.")

    _flush(args.out, out_lines)
    return 0


def _flush(out: Path | None, lines: list[str]) -> None:
    if out is None:
        return
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n[report written] {out}")


if __name__ == "__main__":
    raise SystemExit(main())
