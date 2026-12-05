#!/usr/bin/env python3
"""تست آفلاین wave_rider. بدون MT5.

    python3 tests/test_wave_rider.py

چرا این فایل وجود دارد: سه بار در این کار پیش آمد که `py_compile` پاس شد
ولی اجرا NameError داد، چون تابع بعد از `__main__` تعریف شده بود.
py_compile آن را نمی‌گیرد. این تست می‌گیرد.
"""
import random
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import wave_rider as W  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ✓ {name}")
    else:
        print(f"  ✗ {name}  {detail}")
        FAILS.append(name)


def synth(n=4000, drift=0.05, vol=0.7, seed=3):
    random.seed(seed)
    px = 100.0
    t0 = datetime(2025, 1, 1).timestamp()
    out = []
    for i in range(n):
        px += drift + random.gauss(0, vol)
        o = px
        c = px + random.gauss(0, vol * 0.42)
        out.append([t0 + i * 3600, o, max(o, c) + vol * 0.33,
                    min(o, c) - vol * 0.33, c])
    return out


def main() -> int:
    print("۱) همه‌ی توابعی که main() صدا می‌زند موجود باشند")
    for name in ("backtest_waves", "backtest_stack", "equity_curve",
                 "summarize", "resample", "main", "_atr_wilder", "_ema",
                 "_open", "_close"):
        check(name, hasattr(W, name))

    print("۲) هیچ تابعی بعد از بلوک __main__ تعریف نشده باشد")
    src = (ROOT / "scripts" / "wave_rider.py").read_text(encoding="utf-8")
    main_idx = src.find('if __name__ == "__main__":')
    after = src[main_idx:]
    late = [ln.strip()[:60] for ln in after.splitlines()
            if ln.startswith("def ") or ln.startswith("class ")]
    check("__main__ آخرین بلوک است", not late, f"بعد از __main__: {late}")

    print("۳) backtest_waves روی داده‌ی مصنوعی کار کند")
    b = synth()
    p = W.WaveParams(spread=0.02, usd_per_unit=1.0, slope_atr=0.5)
    r = W.backtest_waves(b, p)
    s = W.summarize(r["trades"])
    check("معامله دارد", s["n"] > 0, f"n={s['n']}")

    print("۴) equity_curve عدد بدهد و با جمع معاملات بخواند")
    eq = W.equity_curve(r["trades"])
    total = round(sum(t["pnl"] for t in r["trades"]), 2)
    check("final == جمع pnl", abs(eq["final"] - total) < 0.01,
          f"{eq['final']} vs {total}")
    check("maxDD >= 0", eq["max_dd"] >= 0)
    check("curve طول درست", len(eq["curve"]) == len(r["trades"]))

    print("۵) backtest_stack با concurrent=1 مثل backtest_waves باشد")
    r1 = W.backtest_stack(b, p, 1)
    s1 = W.summarize(r1["trades"])
    check("تعداد معامله نزدیک", abs(s1["n"] - s["n"]) <= 1,
          f"{s1['n']} vs {s['n']}")

    print("۶) concurrent بالاتر معاملات بیشتری بزند (اهرم)")
    r3 = W.backtest_stack(b, p, 3)
    s3 = W.summarize(r3["trades"])
    check("concurrent=3 معاملات بیشتر", s3["n"] > s1["n"],
          f"{s3['n']} vs {s1['n']}")

    print("۷) resample درست باشد")
    m1 = [[i * 60, 100, 101, 99, 100.5] for i in range(600)]
    check("۶۰۰ کندل M1 → ۱۰ کندل H1", len(W.resample(m1, 60)) == 10)

    print("۸) خط فرمان --help کار کند (یعنی main import می‌شود)")
    rc = subprocess.run([sys.executable, str(ROOT / "scripts" / "wave_rider.py"),
                         "--help"], capture_output=True, text=True)
    check("--help موفق", rc.returncode == 0, rc.stderr[:200])
    check("--concurrent در help هست", "--concurrent" in rc.stdout)

    print("۹) هیچ نامِ تعریف‌نشده‌ای در main() نباشد (باگ B-28)")
    import ast
    import builtins
    tree = ast.parse(src)
    # نام‌هایی که در سطح ماژول تعریف شده‌اند
    defined = set(dir(builtins))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.add(node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    defined.add(t.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            defined.add(node.target.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                defined.add((a.asname or a.name).split(".")[0])
    # نام‌های آزاد داخل main()
    main_fn = next((n for n in ast.walk(tree)
                    if isinstance(n, ast.FunctionDef) and n.name == "main"), None)
    check("main() پیدا شد", main_fn is not None)
    if main_fn is not None:
        local = set()
        for n in ast.walk(main_fn):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                local.add(n.id)
            elif isinstance(n, ast.arg):
                local.add(n.arg)
            elif isinstance(n, ast.ExceptHandler) and n.name:
                local.add(n.name)
            elif isinstance(n, (ast.Import, ast.ImportFrom)):
                for a in n.names:
                    local.add((a.asname or a.name).split(".")[0])
            elif isinstance(n, (ast.FunctionDef, ast.ClassDef)):
                local.add(n.name)
        free = set()
        for n in ast.walk(main_fn):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                if n.id not in local and n.id not in defined:
                    free.add(n.id)
        check("نام آزادِ تعریف‌نشده ندارد", not free, f"گمشده: {sorted(free)}")

    print()
    if FAILS:
        print(f"✗ {len(FAILS)} تست شکست خورد: {', '.join(FAILS)}")
        return 1
    print("✓ همه‌ی تست‌ها پاس شدند")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
