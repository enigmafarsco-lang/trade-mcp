"""Opt-in, dispatch-scoped taps for the read-only native shadow experiment.

No environment switch and no dependency on the recorder in either production router.
Callbacks observe decisions; their return values are never consumed by an engine.
"""

from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any

observer: ContextVar[Any] = ContextVar("native_entry_observer", default=None)

SCHEMA = "native-red-pair/1"
MODELS = ("v5_m5_pullback", "v5_m5_supertrend")
T2_START = datetime(2026, 12, 7, tzinfo=timezone.utc).timestamp()
T2_END = datetime(2026, 12, 12, tzinfo=timezone.utc).timestamp()


def permitted(utc):
    return not T2_START <= utc < T2_END


def identity(name, basket):
    # wave_id alone restarts at one after a thaw. Session and symbol scope the outer stream.
    return f"{name}:{basket['wave_id']}:{float(basket['opened_at']).hex()}"
