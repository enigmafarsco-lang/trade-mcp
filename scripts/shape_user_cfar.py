"""Replay the user's own CFAR-tab settings on ONE raw tick day, trade by trade.

This is the correction round: instead of guessed periods (800/2000) on
aggregated 1-second Dukascopy mids, this script feeds the REAL legacy engine
(`trade_mcp.candle_replay.replay_tick_stream`, cross_mode mechanics of the
studio «معاملات CFAR» tab) with the user's saved settings file verbatim
(e.g. presets/cfar-user/vc-jooon4-userday-sep18_nov06.json):

  MA1=850, MA2(exit)=5000, direction lookback 4 ticks, exit-MA gradient
  lookback 200, MA4=20, grad-sum on MA1 (avg 4, sum 1000, threshold 1300,
  ACC mode on), grad-sum on MA4 (avg 4, sum 1000, threshold 250), lot 0.1,
  commission 0. CFAR1 (W8000/G5/alpha1.4) and CFAR2 (W100/G0/alpha10) are
  drawn in the studio and reported here per trade as diagnostics; in the
  current engine snapshot they do NOT gate entries (cross_mode CFAR is
  display-only — see docs/METHODS-CATALOG-FA.md, method U2). This script
  makes that gap visible instead of hiding it.

Screenshot reference days (user's studio, raw Alpari ticks):
  2026-09-18 : 4 trades, 3W/1L, net +$459.20, PF 34.52  (vc-jooon4 family)
  2026-11-06 : 4 trades, 4W/0L, net +$763.90, PF infinite
  2026-12-01 : 5 trades, 5W/0L, net +$341.80, PF infinite

Usage (on the laptop that holds the raw day files):

  # one day, no warm-up file (MA5000 warms up inside the day)
  python3 scripts/shape_user_cfar.py \
    --settings presets/cfar-user/vc-jooon4-userday-sep18_nov06.json \
    --ticks /path/to/2026-09-18.tick.jsonl.gz

  # with previous day(s) as warm-up only (their trades are not reported)
  python3 scripts/shape_user_cfar.py \
    --settings presets/cfar-user/settings-cfar-vcjooon4-only.json \
    --warmup /path/to/2026-09-17.tick.jsonl.gz \
    --ticks /path/to/2026-09-18.tick.jsonl.gz \
    --out-json /tmp/user_cfar_2026-09-18.json

Tick input formats: .pkl list of (ts,bid,ask) tuples (our old research
pickles), or any text tick file the studio can parse (JSONL/NDJSON/CSV/TSV,
optionally gzipped) — parsed with parse_tick_text by content, so the
studio's per-day files work regardless of their exact suffix.
"""
from __future__ import annotations

import argparse
import gzip
import json
import pickle
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp.candle_replay import (  # noqa: E402
    Tick,
    compute_cfar_thresholds,
    parse_tick_text,
    replay_tick_stream,
)

# Settings keys saved by the studio that the engine does not consume as
# trading inputs (charts / display only in the current snapshot).
DISPLAY_ONLY_KEYS = (
    "cfar1_on", "cfar1_window", "cfar1_guard", "cfar1_alpha",
    "cfar2_on", "cfar2_window", "cfar2_guard", "cfar2_alpha",
    "ma3_grad_lookback", "grad4_lookback", "cfar1_grad_lookback",
    "cfar2_grad_lookback", "ma4_show", "grad4_sum_acc_on",
)


def load_cfar_settings(path: str | Path) -> dict:
    """User settings file -> its cfar_settings dict (or the dict itself)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    settings = data.get("settings", data)
    cfar = settings.get("cfar_settings")
    if isinstance(cfar, dict) and cfar:
        return dict(cfar)
    if "ma_period" in settings:
        return dict(settings)
    raise ValueError(f"{path}: no cfar_settings (and no ma_period) found")


def _num(settings: dict, key: str, cast=object, default=None):
    v = settings.get(key)
    if v is None:
        return default
    return cast(v)


def engine_kwargs(cfar: dict) -> dict:
    """Map cfar_settings onto replay_tick_stream kwargs.

    Mirrors studio ``_tick_stream_kwargs`` for the keys the CFAR tab saves.
    Keys the engine ignores (display-only CFAR lines / chart gradient
    lookbacks) are NOT passed; see DISPLAY_ONLY_KEYS.
    """
    return {
        "cfar_diff_threshold": float(cfar.get("cfar_diff_threshold") or 0.0),
        "cfar_exit_diff_threshold": _num(cfar, "cfar_exit_diff_threshold", float),
        "cfar_window": int(cfar.get("cfar_window") or 50),
        "cfar_guard": 5 if cfar.get("cfar_guard") is None else int(cfar["cfar_guard"]),
        "cfar_alpha": float(cfar.get("cfar_alpha") or 3.0),
        "direction_lookback_ticks": int(cfar.get("direction_lookback_ticks") or 4),
        "cfar_confirm_ticks": int(cfar.get("cfar_confirm_ticks") or 1),
        "slope_mode": str(cfar.get("slope_mode") or "gradient"),
        "ma_period": int(cfar.get("ma_period") or 20),
        "ma_grad_min": _num(cfar, "ma_grad_min", float),
        "ma_grad_max": _num(cfar, "ma_grad_max", float),
        "ma_cfar_max_diff": _num(cfar, "ma_cfar_max_diff", float),
        "ma2_cfar_diff_min": _num(cfar, "ma2_cfar_diff_min", float),
        "ma2_cfar_diff_max": _num(cfar, "ma2_cfar_diff_max", float),
        "stop_loss_usd": _num(cfar, "stop_loss_usd", float),
        "cross_mode": bool(cfar.get("cross_mode", True)),
        "ma_grad_exit": _num(cfar, "ma_grad_exit", float),
        "ma_exit_period": _num(cfar, "ma_exit_period", int),
        "ma_exit_on": bool(cfar.get("ma_exit_on", True)),
        "ma_dir_align_entry": bool(cfar.get("ma_dir_align_entry", False)),
        "ma_dir_oppose_entry": bool(cfar.get("ma_dir_oppose_entry", False)),
        "ma_diff_min": _num(cfar, "ma_diff_min", float),
        "ma_diff_exit_min": _num(cfar, "ma_diff_exit_min", float),
        "ma_grad_flip_ticks": _num(cfar, "ma_grad_flip_ticks", int),
        "ma_grad_flip_reentry_on": bool(cfar.get("ma_grad_flip_reentry_on", False)),
        "ma_grad_flip_reentry_points": _num(cfar, "ma_grad_flip_reentry_points", int),
        "child_trade_on": bool(cfar.get("child_trade_on", False)),
        "child_profit_ticks": _num(cfar, "child_profit_ticks", int),
        "child_profit_usd": _num(cfar, "child_profit_usd", float),
        "ma3_ma1_exit_on": bool(cfar.get("ma3_ma1_exit_on", False)),
        "ma3_ma1_exit_k": _num(cfar, "ma3_ma1_exit_k", int),
        "ma3_period": int(cfar.get("ma3_period") or 20),
        "ma3_var_period": int(cfar.get("ma3_var_period") or 20),
        "ma_flip_entry": bool(cfar.get("ma_flip_entry", False)),
        "nocross_entry_on": bool(cfar.get("nocross_entry_on", False)),
        "nocross_entry_ma3_ma2_ticks": _num(cfar, "nocross_entry_ma3_ma2_ticks", int),
        "nocross_entry_ma3_ma1_ticks": _num(cfar, "nocross_entry_ma3_ma1_ticks", int),
        "nocross_start_on": bool(cfar.get("nocross_start_on", False)),
        "nocross_start_ma3_ma2_ticks": _num(cfar, "nocross_start_ma3_ma2_ticks", int),
        "nocross_start_ma3_ma1_ticks": _num(cfar, "nocross_start_ma3_ma1_ticks", int),
        "grad_avg_n": int(cfar.get("grad_avg_n") or 50),
        "grad_sum_points": _num(cfar, "grad_sum_points", int),
        "grad_sum_threshold": _num(cfar, "grad_sum_threshold", float),
        "grad_sum_acc_on": bool(cfar.get("grad_sum_acc_on", False)),
        "grad_sum_delay_points": _num(cfar, "grad_sum_delay_points", int),
        "grad_sum_delay_pct": _num(cfar, "grad_sum_delay_pct", float),
        "ma4_period": int(cfar.get("ma4_period") or 20),
        "grad4_avg_n": int(cfar.get("grad4_avg_n") or 50),
        "grad4_sum_points": _num(cfar, "grad4_sum_points", int),
        "grad4_threshold": _num(cfar, "grad4_threshold", float),
        "ma_exit_grad_min": _num(cfar, "ma_exit_grad_min", float),
        "ma_exit_gate_on": bool(cfar.get("ma_exit_gate_on", False)),
        "ma_exit_grad_lookback": _num(cfar, "ma_exit_grad_lookback", int),
        "ma_grad_exit_on": bool(cfar.get("ma_grad_exit_on", False)),
        "invert_direction": bool(cfar.get("invert_direction", False)),
        "signal_source": str(cfar.get("signal_source") or "price"),
        "lot": float(cfar.get("lot", 0.01)),
        "usd_per_price_unit_per_lot": float(cfar.get("usd_per_price_unit_per_lot", 100.0)),
        "commission_round_turn_per_lot": float(cfar.get("commission_round_turn_per_lot", 0.0)),
    }


def load_ticks(path: str | Path) -> list[Tick]:
    """Load .pkl (ts,bid,ask) tuples or a studio-style text tick file."""
    p = Path(path)
    if p.suffix == ".pkl":
        rows = pickle.loads(p.read_bytes())
        ticks = []
        for r in rows:
            if hasattr(r, "bid") and hasattr(r, "ts"):      # Tick objects
                ticks.append(r if isinstance(r, Tick) else Tick(float(r.ts), float(r.bid), float(r.ask)))
            else:                                            # (ts, bid, ask) tuples
                ticks.append(Tick(float(r[0]), float(r[1]), float(r[2])))
        ticks.sort(key=lambda t: t.ts)
        return ticks
    opener = gzip.open if p.name.lower().endswith(".gz") else open
    with opener(p, "rt", encoding="utf-8-sig") as fh:
        text = fh.read()
    ticks, _bad = parse_tick_text(text, p.name.removesuffix(".gz"))
    return ticks


def _fmt_ts(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def summarize(trades: list[dict]) -> dict:
    pnls = [float(t.get("net_usd") or 0.0) for t in trades]
    gp = sum(p for p in pnls if p > 0)
    gl = -sum(p for p in pnls if p < 0)
    return {
        "n": len(pnls),
        "wins": sum(1 for p in pnls if p > 0),
        "win_pct": round(100.0 * sum(1 for p in pnls if p > 0) / len(pnls), 1) if pnls else 0.0,
        "gross_profit": round(gp, 2),
        "gross_loss": round(-gl, 2),
        "net": round(sum(pnls), 2),
        "pf": round(gp / gl, 4) if gl > 0 else ("infinite" if gp > 0 else 0.0),
    }


def run(settings_path: str, tick_paths: list[str], warmup_paths: list[str], cfar_diag: bool = True) -> dict:
    cfar = load_cfar_settings(settings_path)
    kw = engine_kwargs(cfar)

    warmup: list[Tick] = []
    for wp in warmup_paths:
        warmup.extend(load_ticks(wp))
    main = load_ticks(tick_paths[0])
    for extra in tick_paths[1:]:
        main.extend(load_ticks(extra))
    main.sort(key=lambda t: t.ts)
    warmup = [t for t in warmup if not main or t.ts < main[0].ts]
    ticks = warmup + main
    report_from = main[0].ts if main else None

    result = replay_tick_stream(ticks, **kw)
    trades = [t for t in result.get("trades") or []
              if report_from is None or float(t["entry_ts"]) >= report_from]
    children = [t for t in result.get("child_trades") or []
                if report_from is None or float(t["entry_ts"]) >= report_from]

    # CFAR1 / CFAR2 diagnostic lines at entry/exit (display-only in engine)
    cfar_diag: dict[str, dict] = {}
    for label, (wkey, gkey, akey, onkey) in (({} if not cfar_diag else {
        "CFAR1": ("cfar1_window", "cfar1_guard", "cfar1_alpha", "cfar1_on"),
        "CFAR2": ("cfar2_window", "cfar2_guard", "cfar2_alpha", "cfar2_on"),
    })).items():
        if cfar.get(onkey) is None and label == "CFAR1":
            w, g, a = cfar.get("cfar_window", 8000), cfar.get("cfar_guard", 5), cfar.get("cfar_alpha", 1.4)
        elif cfar.get(onkey):
            w = int(cfar.get(wkey) or 50); g = int(cfar.get(gkey) or 0); a = float(cfar.get(akey) or 3.0)
        else:
            continue
        cfar_diag[label] = {"window": int(w), "guard": int(g), "alpha": float(a),
                            "thr": compute_cfar_thresholds(ticks, window=int(w), guard=int(g), alpha=float(a))}

    def dist_at(label: str, pos, mid: float):
        thr = cfar_diag.get(label, {}).get("thr") or []
        if pos is None or int(pos) >= len(thr) or thr[int(pos)] is None:
            return None
        return round(mid - float(thr[int(pos)]), 3)

    rows = []
    for t in trades:
        epos = t.get("entry_tick_index")
        # exit tick index is not stored by the engine; diagnostics are at entry
        emid = ((ticks[int(epos)].bid + ticks[int(epos)].ask) / 2.0) if epos is not None and int(epos) < len(ticks) else None
        row = {
            "side": t.get("side"),
            "entry_utc": _fmt_ts(t["entry_ts"]), "exit_utc": _fmt_ts(t["exit_ts"]),
            "entry": t.get("entry"), "exit": t.get("exit"),
            "net_usd": t.get("net_usd"), "reason": t.get("reason"),
            "hold_sec": int(float(t["exit_ts"]) - float(t["entry_ts"])),
        }
        if emid is not None:
            for label in cfar_diag:
                row[f"mid_minus_{label}_at_entry"] = dist_at(label, epos, emid)
        rows.append(row)

    summary = summarize(trades)
    return {
        "settings_file": str(settings_path),
        "ticks_file": [str(p) for p in tick_paths],
        "warmup_files": [str(p) for p in warmup_paths],
        "n_ticks_total": len(ticks), "n_warmup_ticks": len(warmup),
        "engine_kwargs": {k: v for k, v in kw.items()},
        "display_only_keys_in_settings": [k for k in DISPLAY_ONLY_KEYS if k in cfar],
        "summary": summary,
        "n_child_trades": len(children),
        "trades": rows,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--settings", default="presets/cfar-user/vc-jooon4-userday-sep18_nov06.json")
    ap.add_argument("--ticks", nargs="+", required=True, help="day tick file(s) to report on")
    ap.add_argument("--warmup", nargs="*", default=[], help="previous day file(s): warm-up only, trades not reported")
    ap.add_argument("--out-json", default="")
    ap.add_argument("--no-cfar-diag", action="store_true", help="skip CFAR1/CFAR2 diagnostic lines (faster on big months)")
    args = ap.parse_args(argv)
    out = run(args.settings, args.ticks, args.warmup, cfar_diag=not args.no_cfar_diag)
    s = out["summary"]
    print(f"settings : {out['settings_file']}")
    print(f"ticks    : {out['ticks_file']}  warmup={out['n_warmup_ticks']:,}")
    print(f"trades   : n={s['n']} wins={s['wins']} ({s['win_pct']}%) "
          f"gross+={s['gross_profit']:+.2f} gross-={s['gross_loss']:+.2f} net={s['net']:+.2f} PF={s['pf']}")
    print(f"children : {out['n_child_trades']}")
    if out["display_only_keys_in_settings"]:
        print("display-only keys in settings (engine does not gate on them): "
              + ", ".join(out["display_only_keys_in_settings"]))
    for i, r in enumerate(out["trades"], 1):
        diag = " ".join(f"{k}={r[k]}" for k in r if k.startswith("mid_minus_"))
        print(f"{i:2d}. {r['side']:4s} {r['entry_utc']} -> {r['exit_utc']} "
              f"hold={r['hold_sec']}s entry={r['entry']} exit={r['exit']} "
              f"net={r['net_usd']:+.2f} reason={r['reason']} {diag}")
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[write] {args.out_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
