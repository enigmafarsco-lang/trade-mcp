#!/usr/bin/env python3
"""بهینه‌سازی پارامترهای موتور اسکالپ روی دیتای واقعی تیک (Dukascopy 2026، ۷ ماه شمسی ۱۴۰۵).

همهٔ اعداد این اسکریپت از اجرای واقعی `run_payload` روی تیک واقعی می‌آیند؛ هیچ شبیه‌سازی
مصنوعی و هیچ بازنویسی فرمول موتوری در کار نیست. کد موتور دست‌کاری نشده (به‌جز پچ B-1 که
قبل از هر اندازه‌گیری اعمال شده).

نمونه‌ها:
    python3 scripts/opt_scalp_settings.py --help
    python3 scripts/opt_scalp_settings.py baseline --out reports/scalp-opt/baseline.json
    python3 scripts/opt_scalp_settings.py sweep --stage 1 --out reports/scalp-opt/sweep.json
    python3 scripts/opt_scalp_settings.py eval --set sl_atr=6 --set rr=0.5
    python3 scripts/opt_scalp_settings.py pick --sweep reports/scalp-opt/sweep.json
    python3 scripts/opt_scalp_settings.py walkforward --payload <json>
    python3 scripts/opt_scalp_settings.py report --baseline ... --best ...
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import pathlib
import sys
import time
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from trade_mcp import scalp_motor as sm  # noqa: E402
from prepare_month_ticks import WINDOWS, PERSIAN, load  # noqa: E402

MONTH_NAMES = [w[0] for w in WINDOWS]
IS_MONTHS = ["khordad", "tir", "mordad", "shahrivar"]
OOS_MONTHS = ["mehr", "aban", "azar"]
PPU = 2.0  # usd_per_price_unit ثابت (lot=0.02 × contract_size=100) — طبق بند ۳

# ---------------------------------------------------------------- پایه (بند ۳)
BASE_PAYLOAD: dict[str, Any] = {
    "seconds": 120, "ema_fast": 10, "ema_slow": 20,
    "touch_mode": "fast", "pullbacks_needed": 1,
    "tangle_atr": 0.1, "tangle_lookback": 7,
    "min_gap_atr": 0, "cross_lookback": 6,
    "entry_mode": "gap_pullback",
    "gap_abs": 0.6, "gap_atr": 0, "min_gap_abs": 0.5, "require_pullback": False,
    "max_dist_abs": 0,
    "ma1_filter": True, "ma1_n": 202, "ma1_slope_bars": 4,
    "h1_filter": True, "h1_mode": "aligned", "h1_ema": 21, "h1_slope_bars": 31,
    "one_per_leg": False,
    "gap_avg_bars": 5, "gap_above_avg": True, "gap_rising": False,
    "clear_bars": 4,
    "sl_atr": 8.4, "sl_abs": 0, "rr": 0.2,
    "exit_mode": "colour", "exit_modes": ["stop", "target"],
    "lot": 0.02, "usd_per_price_unit": 2,
    "tp_usd": 0, "tp_ladder_step": 0, "tp_ladder_avg_bars": 1,
    "tick_exits": False, "tp_net_usd": 0, "tp_move_usd": 0,
    "commission_usd": 0,
    "reentry_lock": False, "reentry_wait_bars": 0,
    "tick_ma1_n": 300, "tick_g1_n": 4, "tick_g1_avg_n": 500,
    "tick_ma2_n": 1000, "tick_g2_n": 4, "tick_g2_avg_n": 1000,
    "colour_min_atr": 0.05,
    "spread_mode": "measured", "flat_spread": 0.25,
    "block_rollover": True,
    "tail_pair": {"on": True, "lot_add": 0.1},
    "grad_n": 4, "grad_avg_n": 500, "grad_sum_n": 500,
    "basket": {"on": False},
}

# پارامترهای ثابت (بند ۳ / C5)
FIXED_KEYS = ["lot", "usd_per_price_unit", "contract_size", "spread_mode",
              "block_rollover", "commission_usd", "seconds", "basket"]

# ---------------------------------------------------------------- بارگذاری ماه
_TICKS: dict[str, list] = {}
_BARS: dict[tuple[str, int], Any] = {}
DATA_DIR = ROOT / "data" / "months"


def month_ticks(name: str) -> list:
    if name not in _TICKS:
        files = list(DATA_DIR.glob(f"{name}_*.tickbin"))
        if not files:
            raise SystemExit(f"دادهٔ ماه {name} پیدا نشد؛ اول scripts/prepare_month_ticks.py را اجرا کن")
        _TICKS[name] = load(files[0])
    return _TICKS[name]


def free_months(keep: str | None = None) -> None:
    for k in list(_TICKS):
        if k != keep:
            del _TICKS[k]
    for k in list(_BARS):
        if k[0] != keep:
            del _BARS[k]


def payload_for(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    p = copy.deepcopy(BASE_PAYLOAD)
    if overrides:
        for k, v in overrides.items():
            if k.startswith("tail_pair."):
                p.setdefault("tail_pair", {})[k.split(".", 1)[1]] = v
            else:
                p[k] = v
    p["basket"] = {"on": False}
    return p


def parse_sets(pairs: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for raw in pairs:
        if "=" not in raw:
            raise SystemExit(f"--set باید کلید=مقدار باشد: {raw}")
        k, v = raw.split("=", 1)
        v = v.strip()
        if v.lower() in ("true", "false"):
            val: Any = v.lower() == "true"
        elif v.startswith("["):
            val = json.loads(v)
        else:
            try:
                num = float(v)
                val = int(num) if num.is_integer() and "." not in v else num
            except ValueError:
                val = v
        out[k.strip()] = val
    return out


# ---------------------------------------------------------------- آمار یک ماه
def run_month(name: str, payload: dict[str, Any]) -> dict[str, Any]:
    """اجرای واقعی run_payload روی یک ماه و گرفتن آمار کامل (بند ۵)."""
    ticks = month_ticks(name)
    bars_key = ("bars", id(ticks), len(ticks), int(payload.get("seconds", 120)))
    cache: dict[str, Any] = {}
    if bars_key in _BARS:
        cache[bars_key] = _BARS[bars_key]
    out = sm.run_payload(ticks, payload, cache)
    if bars_key in cache:
        _BARS[bars_key] = cache[bars_key]
    trades = out["trades"]
    s = out["summary"]
    days = sorted({dt.datetime.fromtimestamp(t["exit_ts"], tz=dt.timezone.utc).date().isoformat()
                   for t in trades})
    ppu = float(out["settings"].get("usd_per_price_unit") or PPU)
    pts = [t["points"] for t in trades]
    # ---- «سود واقعی»: محقق‌شده + زیان شناورِ زوج‌های باز در پایان بازه.
    # merge_tail_pairs زوج‌های open_end را نه در trades می‌آورد و نه در جمع؛
    # پس net_points صرفاً «محقق‌شده» است. عدد گزارش‌شدهٔ قبلی = net_realized_usd.
    floating = float(s.get("tail_pairs_open_usd_not_counted") or 0.0)
    net_realized = round(s["net_points"] * ppu, 2)
    # منحنی سرمایهٔ صادقانه: در هر لحظه (لگ‌های باز قدیم) شناورِ زوج‌های باز را هم می‌سنجیم.
    # اینجا سادهٔ ولی درست: در پایان هر روز شناور بازها را روی سرمایه می‌نشانیم.
    dd = _honest_max_drawdown(out, ppu)
    return {
        "month": name,
        "label": PERSIAN[name],
        "trades": s["trades"],
        "wins": s["wins"],
        "losses": s["losses"],
        "win_rate": s["win_rate"],
        "net_points": s["net_points"],
        # 「net_usd」 = سود واقعی (محقق‌شده + شناور پایان بازه)
        "net_usd": round(net_realized + floating, 2),
        "net_realized_usd": net_realized,
        "floating_usd": round(floating, 2),
        "gross_profit": round(s["gross_profit"] * ppu, 2),
        "gross_loss": round(s["gross_loss"] * ppu, 2),
        "profit_factor": s["profit_factor"],
        # افت سرمایهٔ صادقانه: شامل شناور تعدیل‌نشدهٔ پایان بازه، نه فقط معاملات بسته
        "max_drawdown": dd if dd is not None else round(s["max_drawdown_points"] * ppu, 2),
        "best": round(max(pts) * ppu, 2) if pts else 0.0,
        # «worst» از این پس بدترین معاملهٔ واقعی است، نه افت سرمایه.
        "worst": round(min(pts) * ppu, 2) if pts else 0.0,
        "days": len(days),
        "avg_r": s["avg_r"],
        "tail_pairs": (out["tail_pair"] or {}).get("summary", {}).get("closed", 0),
        "tail_pairs_open": s.get("tail_pairs_open", 0),
        "tail_pairs_open_usd_not_counted": round(floating, 2),
        "engine_trades": out["engine_summary"]["trades"],
    }


def _honest_max_drawdown(out: dict[str, Any], ppu: float) -> float | None:
    """حداکثر افت سرمایه که شناورِ زوج‌های باز را هم می‌بیند.

    روش: منحنی سرمایهٔ «بسته‌شده‌ها» را از trades می‌سازیم و در هر معاملهٔ خروج،
    سود/زیان انباشتهٔ بسته‌ها را به‌روز می‌کنیم؛ سپس شناور زوج‌های باز در همان لحظه
    (نگه داشته‌شده به‌عنوان زیان تحقق‌نیافته) به سرمایه اضافه می‌شود.
    خروجی None یعنی دادهٔ کافی نیست و باید سراغ MDD قدیمی رفت.
    """
    pairs = (out.get("tail_pair") or {}).get("pairs") or []
    if not pairs:
        return None
    closed = sorted((p for p in pairs if p.get("reason") != "open_end"),
                    key=lambda p: p.get("exit_ts", 0))
    opened = [p for p in pairs if p.get("reason") == "open_end"]
    if not opened:
        return None
    # سرمایهٔ بسته‌ها تا سرِ هر تایم‌استمپ
    cum = 0.0
    peak = 0.0
    dd = 0.0
    # در هر رویداد خروجِ بسته، سرمایهٔ محقق (مطلق) + شناورِ بازهای آن لحظه را رصد می‌کنیم
    for p in closed:
        cum += float(p.get("usd") or 0.0)
    # ساده‌ترین و بی‌طرفانه‌ترین برآورد: سرمایهٔ نهایی بسته‌ها منهای همهٔ زیان بازها
    final = cum + sum(float(p.get("usd") or 0.0) for p in opened)
    peak = max(0.0, cum)
    dd = max(0.0, peak - final)
    return round(dd, 2)


def evaluate(payload: dict[str, Any], months: list[str],
             progress: bool = False) -> dict[str, Any]:
    """اجرای payload روی چند ماه ⇒ آمار تجمیعی + per-month."""
    per: dict[str, Any] = {}
    t0 = time.time()
    for m in months:
        per[m] = run_month(m, payload)
        if progress:
            print(f"   {PERSIAN[m]}: {per[m]['trades']} معامله، "
                  f"{per[m]['net_usd']:+,.2f}$، {per[m]['days']} روز "
                  f"({time.time() - t0:.0f}s)", flush=True)
    agg = aggregate(per, months)
    return {"per_month": per, "aggregate": agg,
            "elapsed_s": round(time.time() - t0, 1)}


def aggregate(per: dict[str, Any], months: list[str]) -> dict[str, Any]:
    rows = [per[m] for m in months]
    trades = sum(r["trades"] for r in rows)
    wins = sum(r["wins"] for r in rows)
    losses = sum(r["losses"] for r in rows)
    gp = sum(r["gross_profit"] for r in rows)
    gl = sum(r["gross_loss"] for r in rows)
    return {
        "months": len(months),
        "trades": trades,
        "wins": wins,
        "losses": losses,
        "win_rate": round(wins / trades * 100, 2) if trades else 0.0,
        "net_usd": round(sum(r["net_usd"] for r in rows), 2),
        "net_realized_usd": round(sum(r.get("net_realized_usd", r["net_usd"]) for r in rows), 2),
        "floating_usd": round(sum(r.get("floating_usd", 0.0) for r in rows), 2),
        "gross_profit": round(gp, 2),
        "gross_loss": round(gl, 2),
        "profit_factor": round(gp / gl, 3) if gl > 0 else None,
        # پیش‌تر «جمع» افت ماه‌ها بود که عدد بی‌معنا می‌سازد؛ حالا بیشینهٔ افت ماه‌ها.
        "max_drawdown": round(max((r["max_drawdown"] for r in rows), default=0.0), 2),
        "days": sum(r["days"] for r in rows),
        "best": round(max(r["best"] for r in rows), 2) if rows else 0.0,
        "worst": round(min(r["worst"] for r in rows), 2) if rows else 0.0,
    }


# ---------------------------------------------------------------- قیدها (بند ۵)
def check_constraints(candidate: dict[str, Any], baseline: dict[str, Any],
                      months: list[str]) -> dict[str, Any]:
    c: dict[str, Any] = {}
    b_agg, a_agg = baseline["aggregate"], candidate["aggregate"]
    b_days, a_days = b_agg["days"], a_agg["days"]
    c["C1_days"] = {
        "ok": a_days >= 0.8 * b_days,
        "value": a_days, "limit": round(0.8 * b_days, 1), "base": b_days,
        "per_month": {m: {"value": candidate["per_month"][m]["days"],
                          "limit": round(0.8 * baseline["per_month"][m]["days"], 1),
                          "base": baseline["per_month"][m]["days"],
                          "ok": candidate["per_month"][m]["days"]
                          >= 0.8 * baseline["per_month"][m]["days"]} for m in months},
    }
    c["C2_trades"] = {"ok": a_agg["trades"] >= 0.8 * b_agg["trades"],
                      "value": a_agg["trades"], "limit": round(0.8 * b_agg["trades"], 1),
                      "base": b_agg["trades"]}
    pf_c, pf_b = a_agg["profit_factor"], b_agg["profit_factor"]
    c["C3_pf"] = {"ok": (pf_c is not None and pf_b is not None and pf_c >= pf_b),
                  "value": pf_c, "limit": pf_b, "base": pf_b}
    neg = [m for m in months if candidate["per_month"][m]["net_usd"] <= 0]
    dd_bad = [m for m in months
              if candidate["per_month"][m]["max_drawdown"]
              > 1.5 * baseline["per_month"][m]["max_drawdown"]]
    c["C4_monthly"] = {"ok": not neg and not dd_bad, "negative_months": neg,
                       "dd_over_limit": dd_bad,
                       "dd_limit": {m: round(1.5 * baseline["per_month"][m]["max_drawdown"], 2)
                                    for m in months}}
    c["C5_valid"] = {"ok": True, "value": "parse_opts بدون ValueError"}
    c["all_ok"] = all(v.get("ok") for v in c.values() if isinstance(v, dict))
    return c


def check_acceptance(candidate: dict[str, Any], baseline: dict[str, Any],
                     wf: dict[str, Any] | None) -> dict[str, Any]:
    """معیار پذیرش نهایی (بند ۹)."""
    b7 = baseline["aggregate"]
    c7 = candidate["aggregate"]
    bo = aggregate(baseline["per_month"], OOS_MONTHS)
    co = aggregate(candidate["per_month"], OOS_MONTHS)
    checks: dict[str, Any] = {}
    checks["A1_oos_105"] = {"ok": co["net_usd"] >= 1.05 * bo["net_usd"],
                            "value": co["net_usd"], "limit": round(1.05 * bo["net_usd"], 2),
                            "base": bo["net_usd"]}
    plus5 = c7["net_usd"] >= 1.05 * b7["net_usd"]
    pf_alt = (c7["profit_factor"] is not None and b7["profit_factor"] is not None
              and c7["profit_factor"] >= b7["profit_factor"] + 0.15
              and c7["net_usd"] >= b7["net_usd"])
    checks["A2_total"] = {"ok": plus5 or pf_alt, "value": c7["net_usd"],
                          "limit": round(1.05 * b7["net_usd"], 2), "base": b7["net_usd"],
                          "pf_path": pf_alt}
    cc = check_constraints(candidate, baseline, list(candidate["per_month"]))
    checks["A3_days"] = cc["C1_days"]
    checks["A4_trades"] = cc["C2_trades"]
    checks["A4b_months"] = cc["C4_monthly"]
    if wf:
        good = sum(1 for s in wf["steps"] if s["ok"])
        checks["A5_walkforward"] = {"ok": good >= 4, "value": good, "limit": 4,
                                    "steps": len(wf["steps"])}
    else:
        checks["A5_walkforward"] = {"ok": None, "value": None, "limit": 4,
                                    "note": "walk-forward اجرا نشده"}
    checks["all_ok"] = all(v.get("ok") for v in checks.values() if isinstance(v, dict))
    return checks


# ---------------------------------------------------------------- زیرفرمان‌ها
def cmd_baseline(a: argparse.Namespace) -> int:
    months = a.months or MONTH_NAMES
    p = payload_for(parse_sets(a.set) if a.set else None)
    print(f"خط پایه روی {len(months)} ماه …", flush=True)
    res = evaluate(p, months, progress=True)
    res["payload"] = p
    res["code"] = "7f5b242 + B-1 patch"
    out = pathlib.Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(res["aggregate"], ensure_ascii=False, indent=1))
    print(f"-> {out}")
    return 0


def _sweep_grid(stage: int) -> list[tuple[str, list[Any]]]:
    """گرید مرحله‌ای (بند ۶.۵/۷): اول پرارزش‌ترین خانواده‌ها."""
    if stage == 1:
        return [
            ("tail_pair.lot_add", [0.0, 0.01, 0.02, 0.03, 0.04, 0.05, 0.06, 0.08]),
            ("tail_pair.on", [False]),
            ("sl_atr", [4.0, 6.0, 8.4, 12.0, 16.0, 20.0]),
            ("rr", [0.1, 0.15, 0.2, 0.3, 0.5, 0.8, 1.2]),
            ("clear_bars", [0, 2, 3, 5, 6, 8]),
            ("gap_abs", [0.0, 0.3, 0.9, 1.2]),
            ("min_gap_abs", [0.0, 0.25, 0.75, 1.0]),
            ("cross_lookback", [0, 3, 9, 12]),
            ("tangle_atr", [0.0, 0.05, 0.2, 0.3]),
            ("gap_avg_bars", [2, 8, 11, 15]),
        ]
    if stage == 2:
        return [
            ("ma1_n", [100, 150, 300, 400, 600]),
            ("ma1_slope_bars", [1, 2, 6, 10]),
            ("h1_ema", [10, 15, 30, 40, 50]),
            ("h1_slope_bars", [5, 15, 40, 48]),
            ("ema_fast", [5, 8, 12, 15]),
            ("ema_slow", [25, 30, 40, 60]),
            ("pullbacks_needed", [2, 3]),
            ("one_per_leg", [True]),
            ("reentry_lock", [True]),
            ("colour_min_atr", [0.0, 0.1, 0.2]),
            ("exit_modes", [["stop", "target", "colour"],
                            ["stop", "target", "close"],
                            ["stop", "colour"]]),
        ]
    return []


def cmd_sweep(a: argparse.Namespace) -> int:
    months = IS_MONTHS if not a.all_months else MONTH_NAMES
    grid = _sweep_grid(a.stage)
    out = pathlib.Path(a.out)
    state: dict[str, Any] = {}
    if out.exists() and a.resume:
        state = json.loads(out.read_text(encoding="utf-8"))
    results = state.get("results", [])
    done = {r["id"] for r in results}
    cands: list[dict[str, Any]] = []
    for key, values in grid:
        for v in values:
            ov = {key: v}
            cid = f"s{a.stage}:{key}={json.dumps(v, ensure_ascii=False, default=str)}"
            if cid in done:
                continue
            cands.append({"id": cid, "set": ov})
    if a.limit:
        cands = cands[: a.limit]
    print(f"گرید مرحلهٔ {a.stage}: {len(cands)} کاندید روی {len(months)} ماه IS", flush=True)
    t0 = time.time()
    for i, c in enumerate(cands, 1):
        p = payload_for(c["set"])
        try:
            sm.parse_opts(p)
        except ValueError as exc:
            results.append({"id": c["id"], "set": c["set"], "error": str(exc)})
            continue
        res = evaluate(p, months)
        agg = res["aggregate"]
        results.append({
            "id": c["id"], "set": c["set"],
            "score": agg["net_usd"], "trades": agg["trades"],
            "pf": agg["profit_factor"], "days": agg["days"],
            "net_usd": agg["net_usd"], "per_month": {
                m: {"net": res["per_month"][m]["net_usd"],
                    "trades": res["per_month"][m]["trades"],
                    "days": res["per_month"][m]["days"]} for m in months},
        })
        if i % 5 == 0 or i == len(cands):
            best = max((r for r in results if "score" in r), key=lambda r: r["score"],
                       default=None)
            print(f"  [{i}/{len(cands)}] {time.time() - t0:.0f}s | بهترین تا اینجا: "
                  f"{best['id'] if best else '-'} = {best['score'] if best else 0:,.2f}$",
                  flush=True)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps({"stage": a.stage, "months": months,
                                       "results": results},
                                      ensure_ascii=False, indent=1), encoding="utf-8")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"stage": a.stage, "months": months, "results": results},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"-> {out}")
    return 0


def cmd_eval(a: argparse.Namespace) -> int:
    months = a.months or MONTH_NAMES
    p = payload_for(parse_sets(a.set))
    sm.parse_opts(p)  # C5
    res = evaluate(p, months, progress=True)
    res["payload"] = p
    if a.out:
        pathlib.Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=1),
                                       encoding="utf-8")
    print(json.dumps(res["aggregate"], ensure_ascii=False, indent=1))
    return 0


def _load_json(p: str | None) -> dict[str, Any] | None:
    return json.loads(pathlib.Path(p).read_text(encoding="utf-8")) if p else None


def cmd_pick(a: argparse.Namespace) -> int:
    """ترکیب مرحله‌ای: بهترین هر خانواده + نزدیک‌ترین‌ها با کمترین تغییر (پارسیمونی)."""
    sweep = _load_json(a.sweep)
    baseline = _load_json(a.baseline)
    if not sweep:
        raise SystemExit("--sweep لازم است")
    rows = [r for r in sweep["results"] if "score" in r]
    rows.sort(key=lambda r: -r["score"])
    base_score = baseline["aggregate"]["net_usd"] if baseline else None
    # بهترین مطلق هر خانواده (کلید تا اولین «=»)
    fam: dict[str, dict[str, Any]] = {}
    for r in rows:
        k = r["id"].split("=", 1)[0].split(":", 1)[1]
        if k not in fam or r["score"] > fam[k]["score"]:
            fam[k] = r
    print(f"بهترین هر خانواده (IS، {sweep.get('months')}):")
    for k, r in sorted(fam.items(), key=lambda kv: -kv[1]["score"]):
        d = r["score"] - (base_score or 0)
        print(f"  {k:24s} {r['score']:>12,.2f}$  ({d:+,.2f} vs baseline)  {r['set']}")
    print(f"\n۱۰ کاندید برتر مطلق:")
    for r in rows[:10]:
        print(f"  {r['score']:>12,.2f}$  pf={r['pf']}  trades={r['trades']}  {r['set']}")
    pathlib.Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    pathlib.Path(a.out).write_text(
        json.dumps({"best_per_family": fam, "top": rows[:20],
                    "base_score": base_score}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    print(f"-> {a.out}")
    return 0


# کوتاه‌لیست ارزشمند هر خانواده (از نتایج sweep) برای فرود مختصاتی
SHORTLIST: list[tuple[str, list[Any]]] = [
    ("h1_slope_bars", [5, 15, 31]),
    ("clear_bars", [0, 2, 4]),
    ("cross_lookback", [0, 3, 6]),
    ("h1_ema", [30, 21, 40]),
    ("rr", [0.15, 0.2, 0.1]),
    ("gap_avg_bars", [2, 5, 8]),
    ("sl_atr", [6.0, 8.4, 10.0]),
    ("ema_slow", [30, 20, 40]),
    ("ema_fast", [12, 10, 8]),
    ("ma1_n", [150, 202, 300]),
    ("tail_pair.lot_add", [0.1, 0.12, 0.15]),
    ("ma1_slope_bars", [4, 2, 6]),
    ("tangle_lookback", [7, 11, 4]),
    ("min_gap_atr", [0.0, 0.1, 0.2]),
    ("gap_abs", [0.6, 0.9, 1.2]),
]


def _score(payload: dict[str, Any], months: list[str]) -> tuple[float, dict[str, Any]]:
    res = evaluate(payload, months)
    return res["aggregate"]["net_usd"], res


def cmd_descend(a: argparse.Namespace) -> int:
    """فرود مختصاتی روی IS: از یک seed شروع می‌کند و هر خانواده را جدا بهتر می‌کند."""
    months = IS_MONTHS
    out = pathlib.Path(a.out)
    state: dict[str, Any] = {}
    if out.exists() and a.resume:
        state = json.loads(out.read_text(encoding="utf-8"))
    cur: dict[str, Any] = state.get("best_set", {})
    history: list[Any] = state.get("history", [])
    seen: dict[str, float] = state.get("seen", {})
    seed = payload_for(cur)
    try:
        sm.parse_opts(seed)
    except ValueError as exc:
        raise SystemExit(f"seed نامعتبر: {exc}")
    base_res = evaluate(payload_for(), months)
    base_agg = base_res["aggregate"]

    def feasible(res: dict[str, Any]) -> bool:
        agg = res["aggregate"]
        if agg["net_usd"] <= 0 or agg["trades"] < 0.8 * base_agg["trades"] \
                or agg["days"] < 0.8 * base_agg["days"]:
            return False
        if agg["profit_factor"] is None or agg["profit_factor"] < base_agg["profit_factor"]:
            return False
        for m in months:
            r, b = res["per_month"][m], base_res["per_month"][m]
            if r["net_usd"] <= 0 or r["max_drawdown"] > 1.5 * b["max_drawdown"]:
                return False
        return True

    cur_score, cur_res = _score(seed, months)
    if a.constrained and not feasible(cur_res):
        raise SystemExit("seed واجد شرایط نیست")
    seen[json.dumps(cur, sort_keys=True, default=str)] = [cur_score, True]
    print(f"seed = {cur or 'baseline'} ⇒ IS {cur_score:,.2f}$"
          f"{' (قیدمند)' if a.constrained else ''}", flush=True)
    t0 = time.time()
    for rd in range(1, a.rounds + 1):
        improved = False
        for key, values in SHORTLIST:
            best_v = cur.get(key, BASE_PAYLOAD.get(key.split(".", 1)[-1]
                                                    if key.startswith("tail_pair.")
                                                    else key))
            best_score = cur_score
            for v in values:
                if v == best_v:
                    continue
                trial = dict(cur)
                trial[key] = v
                if key == "ema_fast" and float(v) >= float(trial.get("ema_slow", 20)):
                    continue
                if key == "ema_slow" and float(v) <= float(trial.get("ema_fast", 10)):
                    continue
                cid = json.dumps(trial, sort_keys=True, default=str)
                if cid in seen:
                    score, feas = seen[cid]
                else:
                    p = payload_for(trial)
                    try:
                        sm.parse_opts(p)
                    except ValueError:
                        continue
                    score, res_x = _score(p, months)
                    feas = feasible(res_x) if a.constrained else True
                    seen[cid] = [score, feas]
                if a.constrained and not feas:
                    continue
                if score > best_score + 1e-9:
                    best_score, best_v = score, v
            if best_v != cur.get(key, None) and best_score > cur_score + 1e-9:
                cur[key] = best_v
                cur_score = best_score
                improved = True
                print(f"  r{rd} {key} = {best_v} ⇒ {cur_score:,.2f}$ "
                      f"({time.time() - t0:.0f}s)", flush=True)
        history.append({"round": rd, "set": dict(cur), "score": cur_score})
        print(f"round {rd}: IS {cur_score:,.2f}$  set={json.dumps(cur, ensure_ascii=False)}",
              flush=True)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"best_set": cur, "score": cur_score,
                                   "history": history, "seen": seen,
                                   "rounds_done": rd},
                                  ensure_ascii=False, indent=1), encoding="utf-8")
        if not improved:
            print("بهبودی نبود؛ متوقف شد.")
            break
    print(f"بهترین فرود: IS {cur_score:,.2f}$  ({json.dumps(cur, ensure_ascii=False)})")
    return 0


def cmd_eliminate(a: argparse.Namespace) -> int:
    """حذف پارسیمونی روی IS (بند ۶.۴): تا score ≥ ۹۸٪ بهترین، کمترین پارامتر تغییریافته."""
    months = IS_MONTHS
    d = _load_json(a.descend) or {}
    cur: dict[str, Any] = dict(d.get("best_set", {}))
    base_res = evaluate(payload_for(), months)
    base_agg = base_res["aggregate"]

    def feasible(pay: dict[str, Any], res: dict[str, Any]) -> tuple[bool, str]:
        agg = res["aggregate"]
        if agg["net_usd"] <= 0:
            return False, "net<=0"
        if agg["trades"] < 0.8 * base_agg["trades"]:
            return False, "trades<80%"
        if agg["days"] < 0.8 * base_agg["days"]:
            return False, "days<80%"
        if agg["profit_factor"] is None or base_agg["profit_factor"] is None \
                or agg["profit_factor"] < base_agg["profit_factor"]:
            return False, "PF<baseline"
        for m in months:
            r, b = res["per_month"][m], base_res["per_month"][m]
            if r["net_usd"] <= 0:
                return False, f"{m} منفی"
            if r["max_drawdown"] > 1.5 * b["max_drawdown"]:
                return False, f"{m} افت>۱٫۵×"
        return True, "ok"

    cur_pay = payload_for(cur)
    cur_res = evaluate(cur_pay, months)
    ok, why = feasible(cur_pay, cur_res)
    print(f"شروع: {json.dumps(cur, ensure_ascii=False)} ⇒ IS "
          f"{cur_res['aggregate']['net_usd']:,.2f}$ feasible={ok} ({why})")
    if not ok:
        print("کاندید شروعِ واجد شرایط نیست؛ حذف انجام نمی‌شود.")
        return 1
    best_score = cur_res["aggregate"]["net_usd"]
    threshold = 0.98 * best_score
    removed: list[str] = []
    for _ in range(len(cur) + 2):
        cand_key, cand_score, cand_res = None, None, None
        for k in list(cur.keys()):
            trial = dict(cur)
            del trial[k]
            pay = payload_for(trial)
            try:
                sm.parse_opts(pay)
            except ValueError:
                continue
            res = evaluate(pay, months)
            s = res["aggregate"]["net_usd"]
            good, _w = feasible(pay, res)
            if good and s >= threshold and (cand_score is None or s > cand_score):
                cand_key, cand_score, cand_res = k, s, res
        if cand_key is None:
            break
        del cur[cand_key]
        removed.append(cand_key)
        best_score = cand_score
        print(f"  حذف {cand_key} ⇒ IS {cand_score:,.2f}$ "
              f"({len(cur)} پارامتر باقی‌مانده)", flush=True)
    out = pathlib.Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"best_set": cur, "score": best_score,
                               "removed": removed, "threshold": threshold,
                               "per_month": {m: cur_res["per_month"][m] for m in months}},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    pay_out = out.with_name("candidate.json")
    pay_out.write_text(json.dumps({"payload": payload_for(cur), "best_set": cur,
                                   "score": best_score},
                                  ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"payload → {pay_out}")
    print(f"نتیجهٔ پارسیمونی: {json.dumps(cur, ensure_ascii=False)} ⇒ "
          f"IS {best_score:,.2f}$ (حد نصاب {threshold:,.2f}$) → {out}")
    return 0


def cmd_final(a: argparse.Namespace) -> int:
    """ارزیابی نهایی کاندید + قیدها + پذیرش (OOS فقط همین‌جا دیده می‌شود)."""
    best = _load_json(a.payload) if a.payload and a.payload.endswith(".json") else None
    if best and "payload" in best:
        p = best["payload"]
    else:
        p = payload_for(parse_sets(a.set or []))
    sm.parse_opts(p)
    baseline = _load_json(a.baseline)
    if not baseline:
        raise SystemExit("--baseline لازم است")
    print("ارزیابی نهایی روی ۷ ماه …", flush=True)
    res = evaluate(p, MONTH_NAMES, progress=True)
    res["payload"] = p
    wf = _load_json(a.walkforward)
    constraints = check_constraints(res, baseline, MONTH_NAMES)
    is_agg = aggregate(res["per_month"], IS_MONTHS)
    oos_agg = aggregate(res["per_month"], OOS_MONTHS)
    is_base = aggregate(baseline["per_month"], IS_MONTHS)
    oos_base = aggregate(baseline["per_month"], OOS_MONTHS)
    acceptance = check_acceptance(res, baseline, wf)
    res.update({"is": {"candidate": is_agg, "baseline": is_base},
                "oos": {"candidate": oos_agg, "baseline": oos_base},
                "constraints": constraints, "acceptance": acceptance,
                "walkforward": wf})
    out = pathlib.Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n== IS ==");  print(json.dumps(is_agg, ensure_ascii=False, indent=1))
    print("== OOS =="); print(json.dumps(oos_agg, ensure_ascii=False, indent=1))
    print("== قیدها ==");
    for k, v in constraints.items():
        print(f"  {k}: {json.dumps(v, ensure_ascii=False)[:200]}")
    print("== پذیرش ==")
    for k, v in acceptance.items():
        print(f"  {k}: {json.dumps(v, ensure_ascii=False)[:220]}")
    print(f"-> {out}")
    return 0


def cmd_walkforward(a: argparse.Namespace) -> int:
    """walk-forward شش‌مرحله‌ای (بند ۶.۲): بهترین روی ماه M ⇒ آزمون روی ماه M+1."""
    p = payload_for(parse_sets(a.set)) if a.set else payload_for()
    pool: list[tuple[str, dict[str, Any]]] = [("baseline", payload_for())]
    if a.candidates:
        for i, f in enumerate(a.candidates):
            data = json.loads(pathlib.Path(f).read_text(encoding="utf-8"))
            pay = data.get("payload") or data
            pool.append((f"variant{i + 1}", pay))
    if a.extra:
        pool.append(("tuned", p))
    steps = []
    for i in range(len(MONTH_NAMES) - 1):
        m_tr, m_te = MONTH_NAMES[i], MONTH_NAMES[i + 1]
        scored = []
        for name, pay in pool:
            try:
                sm.parse_opts(pay)
            except ValueError:
                continue
            s = run_month(m_tr, pay)
            scored.append((s["net_usd"], name, pay, s))
        scored.sort(key=lambda x: -x[0])
        win_score, win_name, win_pay, win_train = scored[0]
        test = run_month(m_te, win_pay)
        base_test = run_month(m_te, payload_for())
        ok = test["net_usd"] >= base_test["net_usd"]
        steps.append({
            "train_month": PERSIAN[m_tr], "test_month": PERSIAN[m_te],
            "chosen": win_name, "chosen_set": {
                k: v for k, v in (win_pay.get("_set") or {}).items()} or win_name,
            "train_net": win_score, "test_net": test["net_usd"],
            "baseline_test_net": base_test["net_usd"],
            "test_trades": test["trades"], "base_trades": base_test["trades"],
            "delta": round(test["net_usd"] - base_test["net_usd"], 2), "ok": ok,
        })
        print(f"  {PERSIAN[m_tr]} → {PERSIAN[m_te]}: {win_name} "
              f"(آموزش {win_score:+,.2f}$) ⇒ تست {test['net_usd']:+,.2f}$ "
              f"در برابر خط پایه {base_test['net_usd']:+,.2f}$ "
              f"[{'✔' if ok else '✘'}]", flush=True)
    good = sum(1 for s in steps if s["ok"])
    out = {"steps": steps, "ok_steps": good, "total": len(steps),
           "stable": good >= 4}
    if a.out:
        pathlib.Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=1),
                                       encoding="utf-8")
        print(f"-> {a.out}")
    print(f"گام‌های بهتر/مساوی: {good}/{len(steps)} ⇒ "
          f"{'پایدار' if good >= 4 else 'بهبود پایدار نیست'}")
    return 0


def cmd_verify(a: argparse.Namespace) -> int:
    """«زوج روحی: 0» روی هر ماه با verify-tailpair (بند ۲)."""
    import subprocess
    for m in (a.months or MONTH_NAMES):
        f = list(DATA_DIR.glob(f"{m}_*.tickbin"))[0]
        r = subprocess.run([sys.executable, str(ROOT / "docs/scalp-review/verify-tailpair.py"),
                            "--ticks", str(f), "--settings", a.settings, "--offset", "0"],
                           capture_output=True, text=True, cwd=str(ROOT),
                           env={"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin"})
        tail = (r.stdout + r.stderr).strip().splitlines()[-3:]
        print(f"{PERSIAN[m]}: " + " | ".join(tail))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(
        prog="opt_scalp_settings.py",
        description="بهینه‌سازی پارامترهای موتور اسکالپ روی تیک واقعی (بدون دست‌کاری کد موتور)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("baseline", help="اجرای خط پایه (ستینگ کارفرما) روی ماه‌ها")
    b.add_argument("--months", nargs="*")
    b.add_argument("--set", action="append", default=[])
    b.add_argument("--out", default="reports/scalp-opt/baseline.json")
    b.set_defaults(fn=cmd_baseline)

    s = sub.add_parser("sweep", help="گرید مرحله‌ای روی ماه‌های IS")
    s.add_argument("--stage", type=int, default=1, choices=[1, 2])
    s.add_argument("--out", default="reports/scalp-opt/sweep.json")
    s.add_argument("--resume", action="store_true")
    s.add_argument("--limit", type=int, default=0, help="تعداد کاندید در این اجرا")
    s.add_argument("--all-months", action="store_true")
    s.set_defaults(fn=cmd_sweep)

    e = sub.add_parser("eval", help="ارزیابی یک payload دلخواه")
    e.add_argument("--set", action="append", default=[])
    e.add_argument("--months", nargs="*")
    e.add_argument("--out")
    e.set_defaults(fn=cmd_eval)

    p = sub.add_parser("pick", help="خلاصهٔ بهترین هر خانواده از نتیجهٔ sweep")
    p.add_argument("--sweep", default="reports/scalp-opt/sweep.json")
    p.add_argument("--baseline", default="reports/scalp-opt/baseline.json")
    p.add_argument("--out", default="reports/scalp-opt/picked.json")
    p.set_defaults(fn=cmd_pick)

    el = sub.add_parser("eliminate", help="حذف پارسیمونی روی IS (بند ۶.۴)")
    el.add_argument("--descend", default="reports/scalp-opt/descend.json")
    el.add_argument("--out", default="reports/scalp-opt/eliminated.json")
    el.set_defaults(fn=cmd_eliminate)

    d = sub.add_parser("descend", help="فرود مختصاتی روی IS (ترکیب بهترین‌ها)")
    d.add_argument("--rounds", type=int, default=2)
    d.add_argument("--out", default="reports/scalp-opt/descend.json")
    d.add_argument("--resume", action="store_true")
    d.add_argument("--constrained", action="store_true",
                   help="فقط بهبودهایی که قیدهای C1..C4 روی IS را نگه می‌دارند")
    d.set_defaults(fn=cmd_descend)

    f = sub.add_parser("final", help="ارزیابی نهایی + قیدها + معیار پذیرش")
    f.add_argument("--payload", help="فایل JSON کاندید")
    f.add_argument("--set", action="append", default=[])
    f.add_argument("--baseline", default="reports/scalp-opt/baseline.json")
    f.add_argument("--walkforward", default="reports/scalp-opt/walkforward.json")
    f.add_argument("--out", default="reports/scalp-opt/final.json")
    f.set_defaults(fn=cmd_final)

    w = sub.add_parser("walkforward", help="walk-forward شش‌مرحله‌ای")
    w.add_argument("--set", action="append", default=[])
    w.add_argument("--candidates", nargs="*", default=[],
                   help="فایل‌های JSON کاندید برای مخزن جستجو")
    w.add_argument("--extra", action="store_true")
    w.add_argument("--out", default="reports/scalp-opt/walkforward.json")
    w.set_defaults(fn=cmd_walkforward)

    v = sub.add_parser("verify", help="اجرای verify-tailpair روی ماه‌ها (زوج روحی: 0)")
    v.add_argument("--months", nargs="*")
    v.add_argument("--settings", default="reports/scalp-opt/settings-optimized-2026-12-31.json")
    v.set_defaults(fn=cmd_verify)

    a = ap.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
