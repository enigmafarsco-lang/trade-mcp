#!/usr/bin/env python3
"""جاروبِ هر نابِ M5 روی تیک ضبط‌شده — همان بازار، تنظیم‌های مختلف.

    # ببین چه ناب‌هایی می‌شوند عوض کرد
    python3 ./scripts/ab_knob_sweep.py --list

    # جاروب stop width
    python3 ./scripts/ab_knob_sweep.py --knob sl_atr_mult --values 1.2 1.6 2.0 \
        --symbols XAUUSD_i --days 20261203 --max-files 2

    # جاروب آستانه‌ی تریل
    python3 ./scripts/ab_knob_sweep.py --knob trail_arm_atr --values 1.5 2.2 3.0 ...

فقط می‌خواند. ORDERS=0.

چرا جدا از ab_sl_atr_sweep:
  آن یکی فقط کف استاپ (min_stop_atr_mult) را عوض می‌کند و ثابت کرد کف
  بی‌فایده است. این یکی مستقیماً نابِ موتور M5 را عوض می‌کند — همان که
  ۶۳٪ ضرر را می‌سازد.

چطور کار می‌کند:
  replay پایه کد را دست نمی‌زند. اینجا patch روی متد کلاس و مقدار
  پیش‌فرض dataclass اعمال می‌شود، در بازه‌ی هر سلول، و بعد کاملاً برداشته
  می‌شود. اگر برداشتن ناموفق باشد، اسکریپت ادامه نمی‌دهد — وگرنه سلول بعدی
  با تنظیم سلول قبلی اجرا می‌شد و کل جدول دروغ بود.
"""
from __future__ import annotations

import argparse
import contextlib
import dataclasses
import json
import os
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _cand in (ROOT / "src", ROOT):
    if (_cand / "trade_mcp" / "__init__.py").exists():
        sys.path.insert(0, str(_cand))
        break

sys.path.insert(0, str(Path(__file__).resolve().parent))

SCRIPT_VERSION = "2026-12-04.1"

# ناب‌هایی که اندازه‌گیری شده‌اند و می‌شود جاروبشان کرد.
# هر کدام با یک جمله که چه چیزی را عوض می‌کند.
KNOBS = {
    "sl_atr_mult":     "عرض استاپ اولیه (× ATR)",
    "trail_arm_atr":   "از چند ATR سود، تریل فعال شود",
    "trail_dist_atr":  "فاصله‌ی تریل از قیمت (× ATR)",
    "be_arm_atr":      "از چند ATR سود، استاپ به سر به سر برود",
    "be_lock_atr":     "چقدر بالای ورود قفل شود",
    "max_hold_bars":   "حداکثر کندل M5 نگه‌داشتن",
    "st_mult":         "ضریب سوپرترند",
    "max_climax_atr":  "سقف هیجان ورود",
    "max_bar_range_atr": "سقف دامنه‌ی کندل ورود",
}


def _engine_classes():
    from trade_mcp.m5_candle_trend_engine import M5CandleTrendConfig, M5CandleTrendEngine
    return M5CandleTrendConfig, M5CandleTrendEngine


@contextlib.contextmanager
def knob(name: str, value):
    """مقدار ناب را در طول بلوک عوض کن، بعد کامل برگردان.

    دو جا نگه داشته می‌شود: مقدار پیش‌فرض کلاس (که با arg خالی استفاده می‌شود)
    و متد ساخت کانفیگ (که arg را صریح می‌دهد). اگر هر دو نباشد، بعضی مسیرها
    ناب را نمی‌بینند و سلول دروغ می‌شود.
    """
    Config, Engine = _engine_classes()
    field = next((f for f in dataclasses.fields(Config) if f.name == name), None)
    if field is None:
        raise SystemExit(f"{name} یک فیلد M5CandleTrendConfig نیست")

    sentinel = object()
    old_default = getattr(Config, name, sentinel)
    patched = []

    setattr(Config, name, value)
    patched.append(("class", name, old_default))

    real_init = Config.__init__

    def init_with_knob(self, *a, **kw):
        real_init(self, *a, **kw)
        setattr(self, name, value)

    Config.__init__ = init_with_knob
    patched.append(("init", name, real_init))

    try:
        yield
    finally:
        for kind, fname, old in patched:
            if kind == "class":
                if old is sentinel:
                    delattr(Config, fname)
                else:
                    setattr(Config, fname, old)
            else:
                Config.__init__ = old

    # اثبات برداشتن — اگر نتوانستیم برگردانیم، ادامه دادن جدول را دروغ می‌کند.
    if getattr(Config, name, sentinel) is not old_default:
        raise SystemExit(f"ناب {name} برداشته نشد — اسکریپت متوقف شد تا جدول دروغ نسازد")
    if Config.__init__ is not real_init:
        raise SystemExit("__init__ برداشته نشد — متوقف شد")


def parse_day(p: Path) -> str | None:
    tail = p.stem.rsplit("_", 1)[-1]
    return tail if tail.isdigit() and len(tail) == 8 else None


def main() -> int:
    ap = argparse.ArgumentParser(description="sweep a config knob over recorded tapes (ORDERS=0)")
    ap.add_argument("--list", action="store_true", help="ناب‌های قابل جاروب")
    ap.add_argument("--logs-dir", type=Path, default=Path.home() / "trade-mcp-live" / "logs")
    ap.add_argument("--knob", default="sl_atr_mult")
    ap.add_argument("--values", nargs="*", default=None)
    ap.add_argument("--symbols", nargs="*", default=["XAUUSD_i"])
    ap.add_argument("--days", nargs="*", default=None)
    ap.add_argument("--max-files", type=int, default=0)
    ap.add_argument("--sample", type=float, default=1.0)
    ap.add_argument("--perm", type=int, default=400)
    ap.add_argument("--json", type=Path, default=None)
    args = ap.parse_args()

    if args.list:
        print("ناب‌هایی که می‌شود جاروب کرد:\n")
        for k, why in KNOBS.items():
            print(f"  {k:22s} {why}")
        print("\nمثال:")
        print("  python3 ./scripts/ab_knob_sweep.py --knob trail_arm_atr \\")
        print("      --values 1.5 2.2 3.0 --symbols XAUUSD_i --max-files 2")
        return 0

    if not args.values:
        print("--values لازم است. با --list ببین چه ناب‌هایی هست.", file=sys.stderr)
        return 2

    knob_name = args.knob
    if knob_name not in KNOBS:
        print(f"ناب ناشناخته: {knob_name}. با --list ببین.", file=sys.stderr)
        return 2

    # مقدارها را به نوع فیلد تبدیل کن (int یا float)
    Config, _ = _engine_classes()
    field = next(f for f in dataclasses.fields(Config) if f.name == knob_name)
    caster = int if field.type in (int, "int") else float
    values = [caster(v) if caster is int else float(v) for v in args.values]

    tapes = []
    for sym in args.symbols:
        for p in sorted(args.logs_dir.glob(f"s1_ticks_{sym}_*.jsonl")):
            if args.days and parse_day(p) not in args.days:
                continue
            tapes.append((sym, p))
    if args.max_files:
        tapes = tapes[: args.max_files]
    if not tapes:
        print(f"نواری پیدا نشد در {args.logs_dir}", file=sys.stderr)
        return 2

    print("=" * 78)
    print(f"KNOB SWEEP  —  {knob_name}   [v{SCRIPT_VERSION}]")
    print("=" * 78)
    print(f"  {KNOBS[knob_name]}")
    print(f"  مقدارها: {values}")
    print(f"  نوارها: {len(tapes)} فایل" + (f"  (روزها: {args.days})" if args.days else ""))
    print()
    print("  ⚠ دلارِ این خروجی دلارِ زنده نیست. فقط جهت و رتبه را بخوان.")

    from ab_stop_atr_replay import replay  # noqa: E402

    table: dict[float, list[dict]] = {v: [] for v in values}
    dead_m5: list[str] = []
    for sym, tape in tapes:
        print()
        print("-" * 78)
        print(f"  {tape.name}")
        for v in values:
            try:
                with knob(knob_name, v):
                    r = replay(tape, symbol=sym, stop_atr=0.0, sample=args.sample)
            except SystemExit as exc:
                print(f"    {knob_name}={v:<6}  ✗ {str(exc).splitlines()[0]}")
                continue
            r["symbol"] = sym
            table[v].append(r)
            print(f"    {knob_name}={v:<6}  بسته {r.get('closed', 0):>4}   "
                  f"سود {float(r.get('net') or 0.0):>10.2f}")

            # آیا موتوری که این ناب مالِ اوست، اصلاً معامله کرد؟
            # اگر نه، این سلول درباره‌ی ناب حرفی نمی‌زند — همان تله‌ای که
            # stop_geometry_test را بی‌معنی کرد.
            if r.get("closed"):
                traded = r.get("engines") or {}
                if not any("M5" in str(k) or "PULLBACK" in str(k) for k in traded):
                    dead_m5.append(tape.name)

    if dead_m5:
        print()
        print("  ⚠ روی این نوارها موتور M5 هیچ معامله‌ای نکرد:")
        for nm in sorted(set(dead_m5)):
            print(f"      {nm}")
        print("    ناب‌های M5 روی چنین نواری هیچ اثری ندارند — نتیجه‌اش")
        print("    «ناب بی‌اثر است» نیست، «این نوار آن موتور را فعال نکرد».")

    def summ(rows):
        n = sum(int(r.get("closed") or 0) for r in rows)
        net = round(sum(float(r.get("net") or 0.0) for r in rows), 2)
        return {"trades": n, "net": net, "per": round(net / n, 3) if n else None}

    print()
    print("=" * 78)
    print("خلاصه")
    print("=" * 78)
    print(f"  {knob_name:>16s} {'معامله':>8s} {'سود':>12s} {'هر معامله':>12s} {'نگه‌داشته':>10s}")
    print("  " + "-" * 62)
    summary = {v: summ(table[v]) for v in values}
    base = summary[values[0]]
    for v in values:
        s = summary[v]
        keep = f"{100.0*s['trades']/base['trades']:.0f}%" if base["trades"] else "—"
        per = f"{s['per']:+.3f}" if s["per"] is not None else "—"
        print(f"  {v:>16.4g} {s['trades']:>8d} {s['net']:>+12.2f} {per:>12s} {keep:>10s}")

    # ── نتیجه‌های یکسان: اگر دو مقدار عیناً یک عدد بدهند، ناب در آن نوار
    # هیچ آستانه‌ای را رد نکرده. این «ناب بی‌اثر است» نیست، «هیچ معامله‌ای به
    # آن آستانه نرسید» است — و خواندنش به‌عنوان روند، اشتباه است.
    classes: dict[tuple, list[float]] = {}
    for v in values:
        key = (summary[v]["trades"], round(summary[v]["net"], 2))
        classes.setdefault(key, []).append(v)
    if len(classes) < len(values):
        print()
        print("=" * 78)
        print("مقدارهایی که نتیجه‌ی یکسان دادند")
        print("=" * 78)
        for (tr, net), vs in sorted(classes.items(), key=lambda kv: -len(kv[1])):
            if len(vs) > 1:
                print(f"  {', '.join(f'{x:g}' for x in vs)}  →  {tr} معامله، {net:+.2f}")
                # دو توضیح ممکن است. عمداً هیچ‌کدام را قطعی نمی‌گویم، چون از
                # این خروجی نمی‌شود فهمید کدام است.
                print("    یعنی هیچ معامله‌ای این ناب را از آن یکی جدا نکرد —")
                print("    یا هیچ معامله‌ای به آستانه نرسید، یا موتوری که ناب مالِ")
                print("    اوست در این نوار معامله نکرد. هر دو یک نتیجه دارند.")
        print()
        print(f"  ⚠ این {len(values)} مقدار در واقع {len(classes)} حالت‌اند، نه {len(values)}.")
        print("    انتخاب واقعی بین این دسته‌هاست، نه بین همه‌ی اعداد.")
        if len(classes) < 2:
            print("    فقط یک حالت واقعی — این جاروب چیزی را مقایسه نکرد.")

    print()
    print("=" * 78)
    print("دروازه ۱ — حداقل نصف معامله‌های خط پایه")
    print("=" * 78)
    ok = [v for v in values if base["trades"] and summary[v]["trades"] >= 0.5 * base["trades"]]
    for v in values:
        print(f"  {v:>8.4g}  {summary[v]['trades']:>5d} معامله  {'✓' if v in ok else '✗ حذف'}")
    if not ok:
        print("\n  هیچ مقداری دروازه را رد نکرد.")
        return 0

    if base["trades"] < 50:
        print()
        print(f"  ⚠ فقط {base['trades']} معامله در کل جاروب. برای حکم، حداقـل ۵۰ لازم است.")
        print("    این را «نشانه» بدانید. با روزهای بیشتر دوباره اجرا کن.")

    best = max(ok, key=lambda v: summary[v]["per"] if summary[v]["per"] is not None else -1e9)
    print()
    print("=" * 78)
    print("دروازه ۲ — بهترین در برابر خط پایه")
    print("=" * 78)
    b, bs = summary[best], summary[values[0]]
    print(f"  خط پایه {knob_name}={values[0]}: {bs['per']:+.3f} دلار/معامله")
    print(f"  بهترین  {knob_name}={best}: {b['per']:+.3f} دلار/معامله")
    if bs["per"] is not None and b["per"] is not None:
        diff = b["per"] - bs["per"]
        print(f"  تفاوت: {diff:+.3f} دلار/معامله")
        # دلارِ replay بی‌معنی است؛ ولی نسبت به 1R معنی پیدا می‌کند.
        # 1R اینجا میانگین باخت است، پس اندازه‌ی اثر را در واحد ریسک می‌گوید.
        losses = [abs(float(r.get("net") or 0.0)) / max(int(r.get("closed") or 0), 1)
                  for r in table[values[0]]
                  if float(r.get("net") or 0.0) < 0 and int(r.get("closed") or 0) > 0]
        if losses:
            one_r = statistics.mean(losses)
            print(f"  1R این جاروب ≈ {one_r:.2f} دلار")
            print(f"  اندازه‌ی اثر: {diff / one_r:+.3f} R به ازای معامله")
            if abs(diff / one_r) < 0.10:
                print()
                print("  ⚠ کمتر از ۰.۱ R. این کوچک‌تر از نویزی است که همین")
                print("    چند نوار دارند — عملاً هیچ.")

    per_cell = [float(r.get("net") or 0.0) / max(int(r.get("closed") or 0), 1)
                for r in table[best] if int(r.get("closed") or 0) > 0]
    print()
    print("=" * 78)
    print("دروازه ۳ — بیرون از نوسان تصادفی؟")
    print("=" * 78)
    if len(per_cell) >= 4:
        import random as _r
        rnd = _r.Random(20261204)
        nulls = sorted(statistics.mean(rnd.choices(per_cell, k=len(per_cell)))
                       for _ in range(args.perm))
        p95 = nulls[int(0.95 * len(nulls)) - 1]
        m = statistics.mean(per_cell)
        print(f"  {len(per_cell)} سلول، میانگین {m:+.3f}")
        print(f"  تصادفی: میانگین {statistics.mean(nulls):+.3f}، p95 {p95:+.3f}")
        print("  ✓ بیرون از بازه" if m > p95 else "  ~ داخل بازه — معنادار نیست")
    else:
        print(f"  ⓘ فقط {len(per_cell)} سلول — آزمون ممکن نیست.")

    print()
    print("=" * 78)
    print("دروازه ۴ — نمادها هم‌نظرند؟")
    print("=" * 78)
    by_sym: dict[str, dict[float, float]] = {}
    for v in values:
        for r in table[v]:
            sym = str(r.get("symbol") or "?")
            n = max(int(r.get("closed") or 0), 1)
            by_sym.setdefault(sym, {}).setdefault(v, 0.0)
            by_sym[sym][v] += float(r.get("net") or 0.0) / n
    agree = tot = 0
    for sym, pm in sorted(by_sym.items()):
        if len(pm) < len(values):
            continue
        tot += 1
        w = max(pm, key=pm.get)
        agree += w == best
        print(f"  {sym:16s} " + "  ".join(f"{v:.2f}:{pm[v]:+.2f}" for v in values) + f"   → {w:.2f}")
    if tot:
        print(f"\n  {agree} از {tot} نماد همین را انتخاب کردند.")
        if agree < tot:
            print("  ⚠ محل جهانی نیست — برای یک نماد درست است، برای دیگری نه.")

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps({str(v): summary[v] for v in values},
                                        indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\n  گزارش → {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
