#!/usr/bin/env python3
"""Surgically install ONLY the GOLD DEMO shadow knobs into a live copy of
src/trade_mcp/m5_candle_trend_engine.py — never a wholesale file swap.

Why: the live copy (~/trade-mcp-live, non-git snapshot) has drifted ~189 diff
lines from the current branch. A blind `cp` would overwrite live-specific code.
This installer changes exactly three anchors and NOTHING else:

  1) adds `import os` after `from __future__ import annotations` (if absent);
  2) renames the `return M5CandleTrendConfig(` of the EMA_PULLBACK builder to
     `cfg = M5CandleTrendConfig(` (drift-tolerant, name-pinned);
  3) inserts the OFF-by-default env block + `return cfg` right before the
     `def build_m5_supertrend_config(` that follows the EMA_PULLBACK builder.

Default behavior stays byte-identical (knobs read only at config build; unset
env => untouched engine). Any anchor missing => abort with NO write.
Idempotent: if the knobs are already present, it exits 0 with "already applied".

Usage:
  python3 scripts/apply_gold_stage_knobs.py --file ~/trade-mcp-live/src/trade_mcp/m5_candle_trend_engine.py            # dry-run (default)
  python3 scripts/apply_gold_stage_knobs.py --file ~/trade-mcp-live/src/trade_mcp/m5_candle_trend_engine.py --yes       # write (backup kept)
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

KNOB_BLOCK = '''    if is_gold:
        # MT5 Demo shadow staging knobs (2026-12-01, evidence pack §9/§10):
        # TRADE_MCP_GOLD_M5_COUNTER_STREAK=3 and TRADE_MCP_GOLD_M5_ATR_LEN=6 stage the
        # leading candidate offline-replay arm for a Demo-only shadow run. Both are
        # OFF unless explicitly set in the process environment, in which case nothing
        # about the engine changes at all (byte-identical defaults). They affect only
        # XAUUSD* (GOLD DEMO); the 21-symbol paper board is not gold and is untouched.
        cse = os.environ.get("TRADE_MCP_GOLD_M5_COUNTER_STREAK", "").strip()
        atl = os.environ.get("TRADE_MCP_GOLD_M5_ATR_LEN", "").strip()
        if cse:
            cfg.counter_streak_exit_bars = int(float(cse))
        if atl:
            cfg.atr_len = int(float(atl))
    return cfg'''

IMPORT_ANCHOR = "from __future__ import annotations\n"
OPEN_ANCHOR = '    return M5CandleTrendConfig(\n        name="M5_EMA_PULLBACK_PRO",'
OPEN_REPLACEMENT = '    cfg = M5CandleTrendConfig(\n        name="M5_EMA_PULLBACK_PRO",'
END_RE = re.compile(
    r"(        active_server_hours=active_server_hours,\n    \)\n)(\n*)(def build_m5_supertrend_config\()"
)
END_REPLACEMENT = "\1".replace("\\1", "\1")  # not used; see below


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", required=True)
    ap.add_argument("--yes", action="store_true", help="write the changes (default: dry-run)")
    args = ap.parse_args()
    p = Path(args.file).expanduser()
    if not p.is_file():
        print(f"error: file not found: {p}")
        return 2
    text = p.read_text(encoding="utf-8")

    if "TRADE_MCP_GOLD_M5_COUNTER_STREAK" in text:
        print("already applied — nothing to do")
        return 0

    new = text
    added_import = False
    if "import os\n" not in new:
        if (IMPORT_ANCHOR + "\n") in new:
            new = new.replace(IMPORT_ANCHOR + "\n", IMPORT_ANCHOR + "\nimport os\n", 1)
        elif IMPORT_ANCHOR in new:
            new = new.replace(IMPORT_ANCHOR, IMPORT_ANCHOR + "import os\n", 1)
        else:
            print('error: anchor "from __future__ import annotations" not found — abort, no changes written')
            return 2
        added_import = True
    if OPEN_ANCHOR not in new:
        print('error: pullback-builder return anchor not found — abort, no changes written')
        return 2
    new = new.replace(OPEN_ANCHOR, OPEN_REPLACEMENT, 1)
    mend = list(END_RE.finditer(new))
    if len(mend) != 1:
        print(f'error: EMA_PULLBACK end anchor matched {len(mend)} times (expected 1) — abort, no changes written')
        return 2
    new = new[: mend[0].start()] + mend[0].group(1) + KNOB_BLOCK + "\n\n\n" + mend[0].group(3) + new[mend[0].end():]
    if "is_gold" not in new:
        print('error: is_gold not found — abort, no changes written')
        return 2

    # full parse check (no imports executed)
    try:
        compile(new, str(p), "exec")
    except SyntaxError as exc:
        print(f"error: syntax check failed ({exc}) — abort, no changes written")
        return 2

    n_cse = new.count("TRADE_MCP_GOLD_M5_COUNTER_STREAK")
    n_atl = new.count("TRADE_MCP_GOLD_M5_ATR_LEN")
    if (n_cse, n_atl) != (2, 2):
        print(f"error: knob block looks wrong (CSE={n_cse}, ATL={n_atl}) — abort, no changes written")
        return 2

    if not args.yes:
        print("DRY-RUN OK — all anchors verified, parse check passed.")
        print(f"  import os added: {added_import}")
        print("  knob block inserted before build_m5_supertrend_config; defaults stay byte-identical.")
        print(f"  re-run with --yes to write (backup kept next to the file)")
        return 0

    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = p.with_name(p.name + f".bak-{ts}")
    shutil.copy2(p, backup)
    p.write_text(new, encoding="utf-8")
    print(f"applied — backup: {backup}")
    print(f"verify: grep -n TRADE_MCP_GOLD_M5 {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
