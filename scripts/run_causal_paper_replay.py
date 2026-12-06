#!/usr/bin/env python3
"""Run the local, causal, paper-only replay.

The decisions file is intentionally supplied separately.  It must be produced
by the current model from each context prefix in chronological order; this
runner never asks OpenCode, never connects to MT5, and never sends an order.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from trade_mcp.causal_replay import (  # noqa: E402
    DecisionContext,
    ReplayConfig,
    ReplayDataError,
    context_fingerprint,
    load_records,
    run_causal_replay,
    write_report,
)


def _load_decisions(path: Path) -> list[dict[str, Any]]:
    raw = path.read_text(encoding="utf-8")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        output = []
        for line_number, line in enumerate(raw.splitlines(), 1):
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ReplayDataError(f"invalid decision JSON on line {line_number}") from exc
            if not isinstance(item, dict):
                raise ReplayDataError(f"decision line {line_number} is not an object") from None
            output.append(item)
        if not output:
            raise ReplayDataError("decision file is empty") from None
        return output
    if isinstance(payload, dict):
        payload = payload.get("decisions", [payload])
    if not isinstance(payload, list) or any(not isinstance(item, dict) for item in payload):
        raise ReplayDataError("decision file must be a JSON array or JSONL objects")
    if not payload:
        raise ReplayDataError("decision file is empty")
    return payload


class DecisionBook:
    """Chronological, fail-closed adapter for decisions made outside the runner."""

    def __init__(self, items: list[dict[str, Any]]):
        self.items = items
        self.index = 0

    def __call__(self, context: DecisionContext) -> dict[str, Any]:
        if self.index >= len(self.items):
            raise ValueError("decision file ended before the replay cycle")
        item = self.items[self.index]
        self.index += 1
        expected_cycle = item.get("cycle_index")
        if expected_cycle is not None and int(expected_cycle) != context.cycle_index:
            raise ValueError(
                f"decision cycle_index {expected_cycle} does not match {context.cycle_index}"
            )
        expected_cutoff = item.get("decision_cutoff") or item.get("as_of")
        if expected_cutoff is not None and str(expected_cutoff) != context.as_of.isoformat():
            raise ValueError("decision cutoff does not match the causal context")
        expected_hash = item.get("context_sha256")
        if expected_hash is not None and str(expected_hash) != context_fingerprint(context):
            raise ValueError("decision context hash does not match the local prefix")
        decision = item.get("decision", item)
        if not isinstance(decision, dict):
            raise ValueError("decision field must be an object")
        return decision


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", required=True, help="local CSV, JSON, JSONL, or a tick-file directory")
    parser.add_argument("--decisions", required=True, help="chronological JSONL/JSON decision file")
    parser.add_argument("--mode", choices=("auto", "tick", "m1"), default="auto")
    parser.add_argument(
        "--naive-timezone", default="",
        help="verified timezone for naive broker wall-clock timestamps; never inferred from a column name",
    )
    parser.add_argument(
        "--file-pattern", default="*.jsonl",
        help="when --data is a directory, the local JSON/JSONL glob to read",
    )
    parser.add_argument("--symbol", default="XAUUSD")
    parser.add_argument("--warmup-minutes", type=int, default=180)
    parser.add_argument("--lookback-minutes", type=int, default=180)
    parser.add_argument("--decision-interval-seconds", type=int, default=60)
    parser.add_argument("--entry-wait-seconds", type=int, default=300)
    parser.add_argument("--default-horizon-seconds", type=int, default=900)
    parser.add_argument("--max-horizon-seconds", type=int, default=10800)
    parser.add_argument("--max-cycles", type=int, default=10000)
    parser.add_argument("--cash-multiplier", type=float, default=None,
                        help="optional explicit USD-per-price-unit-per-volume multiplier")
    parser.add_argument("--out", default="",
                        help="report path; default is an ignored logs/ JSON file")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.warmup_minutes <= 0 or args.lookback_minutes <= 0:
        raise SystemExit("warmup and lookback must be positive")
    records = load_records(
        args.data,
        mode=args.mode,
        naive_time_basis=args.naive_timezone or "reject",
        file_pattern=args.file_pattern,
    )
    decisions = _load_decisions(Path(args.decisions).expanduser())
    config = ReplayConfig(
        symbol=args.symbol,
        warmup_minutes=args.warmup_minutes,
        context_lookback_minutes=args.lookback_minutes,
        decision_interval_seconds=args.decision_interval_seconds,
        entry_wait_seconds=args.entry_wait_seconds,
        default_horizon_seconds=args.default_horizon_seconds,
        max_horizon_seconds=args.max_horizon_seconds,
        max_cycles=args.max_cycles,
        cash_multiplier=args.cash_multiplier,
    )
    report = run_causal_replay(records, DecisionBook(decisions), config=config)
    report["source"]["loader_contract"] = {
        "naive_time_basis": args.naive_timezone or "reject",
        "file_pattern": args.file_pattern,
        "timestamp_column_names_are_not_timezone_proof": True,
    }
    output = Path(args.out).expanduser() if args.out else ROOT / "logs" / (
        f"causal-paper-replay-{uuid.uuid4().hex[:12]}.json"
    )
    write_report(output, report)
    print(json.dumps({
        "ok": True,
        "paper": True,
        "execution_authorized": False,
        "report": str(output),
        "source_rows": report["source"]["rows"],
        "summary": report["summary"],
    }, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
