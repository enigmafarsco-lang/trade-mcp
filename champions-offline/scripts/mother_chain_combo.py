#!/usr/bin/env python3
"""اجرای هم‌زمان قانون ۲ ضرر و ۳ ضرر روی مادرهای baseline، بدون دوباره‌شماری.

ترتیب اجرا:
  ۱) قانون ۲ ضرر: بعد از بسته‌شدن دومین ضرر پشت سر هم، تا K2 کندل
     (پیش‌فرض ‎۲۰۰) ورود جدید حذف می‌شود.
  ۲) روی معامله‌هایی که از مرحله‌ی ۱ رد شده‌اند، زنجیره‌های ضرر از
     نو با ترتیب بازشدن حساب می‌شوند. فقط اگر در این مجموعه‌ی باقی‌مانده
     سه ضرر پشت سر هم تشکیل شود، قانون ۳ ضرر اجرا می‌شود: بعد از
     بسته‌شدن سومین ضرر، تا K3 کندل (پیش‌فرض ‎۳۰۰۰) ورود جدید حذف
     می‌شود.

پس ضرر سومی که در مرحله‌ی ۱ حذف شده باشد، در مرحله‌ی ۲ اصلاً شمرده
نمی‌شود و تریگر جدا نمی‌سازد. سه ضرر اول هر زنجیره حذف نمی‌شوند؛ حذف
فقط برای ورودهای بعد از بسته‌شدن ضررِ تریگر است. مبنا فقط معاملات
مادر baseline است و بازپخش دوباره‌ی انجین نیست.

اجرا:
    python3 scripts/mother_chain_combo.py --mt5-csv "$CSV" --variants baseline
"""
from __future__ import annotations

import argparse
import bisect
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import champions_offline_report as cor  # noqa: E402
import child_no_return_analysis as cna  # noqa: E402


def load_data(a):
    if a.mt5_csv:
        csv_path = Path(a.mt5_csv).expanduser()
        bars, spreads, idx = cna.load_bars(csv_path)
        spec = cor.load_spec(csv_path, None)
        stt = csv_path.stat()
        return bars, spreads, idx, spec, f"{csv_path.resolve()}|{stt.st_size}|{int(stt.st_mtime)}", str(csv_path)
    if a.tick_file:
        tf = Path(a.tick_file).expanduser()
        bars, spreads, _m = cor.load_s1_ticks([tf])
        idx = [int(b[0]) for b in bars]
        spec = cor.load_spec(tf, None)
        stt = tf.stat()
        return bars, spreads, idx, spec, f"{tf.resolve()}|{stt.st_size}|{int(stt.st_mtime)}", f"tick file {tf.name}"
    ld = Path(a.logs_dir).expanduser()
    files = sorted(ld.glob(f"s1_ticks_{a.symbol}_*.jsonl*"))
    if not files:
        raise SystemExit(f"No s1_ticks_{a.symbol}_*.jsonl in {ld}")
    bars, spreads, _m = cor.load_s1_ticks(files)
    idx = [int(b[0]) for b in bars]
    spec = cor.load_spec(files[0], None)
    sig = "logs|" + "|".join(f"{f.name}:{f.stat().st_size}" for f in files)
    return bars, spreads, idx, spec, sig, f"{len(files)} tick-log files in {ld}"


def summarize(trades):
    won = [t for t in trades if t["_won"]]
    lost = [t for t in trades if not t["_won"]]
    return {"trades": len(trades), "won_n": len(won),
            "gross_profit_usd": round(sum(t["net_after_cost_usd"] for t in won), 2),
            "lost_n": len(lost),
            "gross_loss_usd": round(sum(t["net_after_cost_usd"] for t in lost), 2),
            "net_usd": round(sum(t["net_after_cost_usd"] for t in trades), 2)}


def apply_cooldown(trades, trigger_n, cooldown):
    """One pass: streaks on this input (entry order), skip entries that
    open within `cooldown` candles after the trigger loss close."""
    cur = 0
    sid = 0
    for t in trades:
        if not t["_won"]:
            if cur == 0:
                sid += 1
            cur += 1
            t["_sid"] = sid
            t["_spos"] = cur
        else:
            cur = 0
            t["_sid"] = 0
            t["_spos"] = 0
    members = {}
    for t in trades:
        if t["_sid"]:
            members.setdefault(t["_sid"], []).append(t)
    trigger_idxs = [ms[trigger_n - 1]["_close_idx"] for ms in members.values()
                    if len(ms) >= trigger_n]
    kept, skipped = [], []
    for t in trades:
        if any(0 < t["_open_idx"] - ci <= cooldown for ci in trigger_idxs):
            skipped.append(t)
        else:
            kept.append(t)
    return kept, skipped, len(trigger_idxs)


def main():
    ap = argparse.ArgumentParser(description="Combined 2-loss and 3-loss cooldowns, no double counting (ORDERS=0)")
    ap.add_argument("--mt5-csv", default=None)
    ap.add_argument("--logs-dir", default=None)
    ap.add_argument("--tick-file", default=None)
    ap.add_argument("--symbol", default="XAUUSD_i")
    ap.add_argument("--variants", nargs="*", default=["baseline"])
    ap.add_argument("--capital", type=float, default=1000.0)
    ap.add_argument("--risk-pct", type=float, default=1.5)
    ap.add_argument("--commission", type=float, default=7.0)
    ap.add_argument("--cache", default="champions_studio_cache.json")
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--k2", type=int, default=200)
    ap.add_argument("--k3", type=int, default=3000)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    if sum(bool(x) for x in (a.mt5_csv, a.logs_dir, a.tick_file)) != 1:
        raise SystemExit("give exactly one of --mt5-csv, --logs-dir or --tick-file")
    bars, spreads, idx, spec, data_sig, source = load_data(a)
    print(f"{len(bars):,} M1 bars loaded ({source})", file=sys.stderr)

    trades = {}
    if not a.no_cache:
        trades = cna.trades_from_cache(data_sig, a.variants, Path(a.cache))
        for v in trades:
            print(f"  {v}: {len(trades[v])} trades from studio cache", file=sys.stderr)
    missing = [v for v in a.variants if v not in trades]
    if missing:
        trades.update(cna.trades_by_replay(bars, spreads, spec, missing, a))

    report = {"source": source, "variants": {}}
    for name in a.variants:
        trs = []
        for t in trades.get(name, []):
            e = dict(t)
            e["_open_idx"] = bisect.bisect_left(idx, int(t["opened_at"]))
            e["_close_idx"] = bisect.bisect_right(idx, int(t["closed_at"])) - 1
            e["_won"] = t["net_after_cost_usd"] > 0
            trs.append(e)
        trs.sort(key=lambda t: t["opened_at"])

        base = summarize(trs)
        kept2, skipped2, trig2 = apply_cooldown(trs, 2, a.k2)
        row2 = summarize(kept2)
        kept3, skipped3, trig3 = apply_cooldown(kept2, 3, a.k3)
        both = summarize(kept3)
        kept3only, _sk3only, _trig3only = apply_cooldown(list(trs), 3, a.k3)
        row3only = summarize(kept3only)

        report["variants"][name] = {
            "k2": a.k2, "k3": a.k3,
            "no_filter": base,
            "rule2_triggers": trig2, "rule2_skipped": summarize(skipped2), "after_rule2": row2,
            "rule3_triggers_on_survivors": trig3, "rule3_skipped_on_survivors": summarize(skipped3),
            "both_combined": both, "rule3_only_for_reference": row3only,
            "total_removed_both": summarize([t for t in trs if id(t) not in {id(z) for z in kept3}]),
        }

        print(f"\n===== {name}: {len(trs)} mother trades (baseline only) =====")
        print(f"rule2: after 2 straight losses, skip {a.k2} candles | triggers {trig2}")
        print(f"rule3: on rule-2 survivors, after 3 straight losses, skip {a.k3} candles | triggers {trig3}")
        print(f"  {'row':<24} {'kept':>5} {'wonN':>5} {'profit $':>11} {'lostN':>5} {'loss $':>11} {'net $':>11}")
        for label, v in [("no_filter", base), ("after_rule2", row2),
                         ("both_combined", both), ("rule3_only_ref", row3only)]:
            print(f"  {label:<24} {v['trades']:>5} {v['won_n']:>5} {v['gross_profit_usd']:>+11.2f} "
                  f"{v['lost_n']:>5} {v['gross_loss_usd']:>+11.2f} {v['net_usd']:>+11.2f}")
        rm = report["variants"][name]["total_removed_both"]
        print(f"  removed by both: {rm['trades']} trades (won {rm['won_n']} {rm['gross_profit_usd']:+.2f}, "
              f"lost {rm['lost_n']} {rm['gross_loss_usd']:+.2f}, net {rm['net_usd']:+.2f})")

    if a.out:
        Path(a.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nwrote {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
