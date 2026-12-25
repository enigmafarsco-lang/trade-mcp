#!/usr/bin/env python3
"""Launch the read-only FROZEN_V2 Studio (ORDERS=0, no MT5 connection)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from trade_mcp.v2_studio_app import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
