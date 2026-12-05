#!/usr/bin/env python3
"""کدام نسخه از هر ابزار را داری؟

    sh ./versions

نام فایل نقطه ندارد تا پایانه آن را لینک نکند.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

TOOLS = [
    ("lossconc", "scripts/loss_concentration.py"),
    ("entryanc", "scripts/entry_anatomy.py"),
    ("tapeoff", "scripts/entry_tape_context.py"),
    ("reentry",  "scripts/reentry_anatomy.py"),
    ("backfill", "scripts/backfill_peak.py"),
    ("walk",     "scripts/symbol_walk_forward.py"),
    ("sessiongive", "scripts/session_giveback.py"),
    ("patched",  "scripts/patched_check.py"),
    ("core",     "scripts/core_preset.py"),
    ("edgecheck","scripts/edge_check.py"),
    ("simple",   "scripts/simple_replay.py"),
    ("replay",   "scripts/true_replay.py"),
    ("tune",     "scripts/tune_symbol.py"),
    ("lab",      "scripts/entry_lab.py"),
    ("tf",       "scripts/fetch_tf.py"),
    ("wave",     "scripts/wave_rider.py"),
    ("battery",  "scripts/wave_battery.py"),
    ("spike",    "scripts/spike_check.py"),
    ("ticks",    "scripts/ticks_probe.py"),
    ("scan",     "scripts/spike_scan.py"),
    ("clock",    "scripts/clock_check.py"),
    ("spikebot", "scripts/spike_engine.py"),
]

print("=" * 62)
print("VERSIONS  —  چه چیزی در این پوشه داری؟")
print("=" * 62)
print("  %-10s %-8s %-8s %-16s" % ("پوشه", "پوشش", "اسکریپت", "نسخه"))
print("  " + "-" * 56)
missing = 0
for wrap, script in TOOLS:
    w = ROOT / wrap.strip()
    s = ROOT / script
    has_w = "هست" if w.exists() else "نیست"
    has_s = "هست" if s.exists() else "نیست"
    ver = "—"
    if s.exists():
        m = re.search(r'SCRIPT_VERSION\s*=\s*"([^"]+)"', s.read_text(encoding="utf-8", errors="replace"))
        ver = m.group(1) if m else "?"
    if not w.exists() or not s.exists():
        missing += 1
    print(f"  {wrap:10s} {has_w:8s} {has_s:8s} {ver:16s}")

print()
if missing:
    print(f"  ⚠ {missing} ابزار ناقص است — آرشیو قدیمی است.")
    print("    دوباره دانلود کن (مرحله‌ی curl و ls -l و tar جدا از هم).")
else:
    print("  ✓ همه‌ی ابزارها و پوشش‌ها هستند.")
print()
print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
