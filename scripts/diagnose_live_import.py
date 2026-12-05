"""کدام فایل موتور M5 واقعاً import می‌شود؟

چرا لازم است: کپی‌کردن `src/trade_mcp/` در پوشه‌ی زنده زمانی بی‌فایده است که
پایتون آن پوشه‌ی `src/` را در `sys.path` نداشته باشد و به‌جایش یک نسخه‌ی نصب‌شده
در `.venv/lib/.../site-packages/` را import کند. آن‌وقت فایل روی دیسک عوض شده
ولی کد اجراشده همان قدیمی است.

اجرا با همان پایتونی که راننده با آن اجرا می‌شود:

    cd ~/trade-mcp-live
    .venv/bin/python ~/lat-audit/scripts/diagnose_live_import.py

هیچ چیزی را تغییر نمی‌دهد؛ فقط می‌خواند و گزارش می‌دهد.
"""

from __future__ import annotations

import inspect
import sys
from pathlib import Path


def main() -> int:
    print("=" * 68)
    print("1) پایتونِ در حال اجرا")
    print("=" * 68)
    print(f"  executable : {sys.executable}")
    print(f"  cwd        : {Path.cwd()}")

    print()
    print("=" * 68)
    print("2) ماژول trade_mcp از کجا import شد؟")
    print("=" * 68)
    try:
        import trade_mcp
    except Exception as exc:  # noqa: BLE001 - the diagnosis is the point
        print(f"  ✗ import نشد: {exc!r}")
        return 1
    print(f"  trade_mcp.__file__ = {getattr(trade_mcp, '__file__', '?')}")
    root = Path(getattr(trade_mcp, "__file__", "")).resolve().parent
    print(f"  پوشه‌ی ماژول      = {root}")
    print(f"  داخل trade-mcp-live است؟ {'بله' if 'trade-mcp-live' in str(root) else '✗ نه'}")

    print()
    print("=" * 68)
    print("3) فایلی که واقعاً اجرا می‌شود چه دارد؟")
    print("=" * 68)
    engine_file = root / "m5_candle_trend_engine.py"
    print(f"  فایل: {engine_file}")
    if not engine_file.exists():
        print("  ✗ این فایل در آن مسیر نیست")
    else:
        src = engine_file.read_text(errors="ignore")
        for field in ("peak_favorable", "stop_at_entry", "atr_at_entry"):
            quoted = '"' + field + '"'
            mark = "✓ هست" if quoted in src else "✗ نیست"
            print(f"    {field:18s} {mark}")
        import datetime as _dt
        stamp = _dt.datetime.fromtimestamp(engine_file.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        print(f"    آخرین تغییر: {stamp}")

    print()
    print("=" * 68)
    print("4) خود کلاس چه می‌گوید (نتیجه‌ی قطعی)")
    print("=" * 68)
    try:
        from trade_mcp.m5_candle_trend_engine import M5CandleTrendEngine as E

        body = inspect.getsource(E._close_basket)
    except Exception as exc:  # noqa: BLE001
        print(f"  ✗ نشد: {exc!r}")
        return 1
    for field in ("peak_favorable", "stop_at_entry", "atr_at_entry"):
        quoted = '"' + field + '"'
        mark = "✓ در کد کلاس" if quoted in body else "✗ در کد کلاس نیست"
        print(f"    {field:18s} {mark}")

    print()
    print("=" * 68)
    print("5) مسیرهایی که sys.path به trade_mcp می‌دهند")
    print("=" * 68)
    seen = [p for p in sys.path if p]
    for p in seen:
        cand = Path(p) / "trade_mcp"
        if cand.is_dir():
            has = (cand / "m5_candle_trend_engine.py").exists()
            mark = "★" if Path(p).resolve() == root.parent else " "
            print(f"  {mark} {p}   (m5: {'هست' if has else 'نیست'})")
    print("  ★ = همان جایی که import از آن آمد")

    print()
    print("=" * 68)
    print("6) حکم")
    print("=" * 68)
    ok = True
    for f in ("peak_favorable", "stop_at_entry", "atr_at_entry"):
        if ('"' + f + '"') not in body:
            ok = False
    in_live = "trade-mcp-live" in str(root)
    if ok and in_live:
        print("  ✓ کد نو دقیقاً همان چیزی است که اجرا می‌شود. یک معامله‌ی جدید ببین.")
    elif ok and not in_live:
        print("  ⚠ کد نو هست، ولی از پوشه‌ی دیگری import می‌شود (نه trade-mcp-live).")
        print(f"    مسیر واقعی: {root}")
        print("    => پایتون نسخه‌ی نصب‌شده را می‌خواند، نه src/ را.")
        print("    راه حل: از همان پوشه‌ای که import می‌شود آپدیت کن، یا نصب را editable کن:")
        print("       cd <پوشه‌ی زنده> && .venv/bin/pip install -e .")
    else:
        print("  ✗ کدی که اجرا می‌شود قدیمی است. کپی در مسیر درست انجام نشده.")
        print(f"    باید این فایل را عوض کنی: {engine_file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
