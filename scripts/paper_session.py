#!/usr/bin/env python3
"""Turn-by-turn local paper session controlled by the current model.

Typical workflow:

  1. init: read the user's local file and print only the first prefix context.
  2. decide: record the current model's decision; print its paper outcome and
     the next prefix context.
  3. repeat decide until the session is finished.

This script never imports the broker bridge, OpenCode, or an order API.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from trade_mcp.causal_replay import (  # noqa: E402
    CausalPaperSession,
    DecisionContext,
    ReplayConfig,
    ReplayDataError,
    load_records,
    write_report,
)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ReplayDataError(f"file does not exist: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ReplayDataError(f"invalid JSON file: {path}") from exc
    if not isinstance(payload, dict):
        raise ReplayDataError(f"JSON file must contain an object: {path}")
    return payload


def _write_state(
    path: Path, session: CausalPaperSession, *,
    loader_contract: dict[str, str | bool] | None = None,
) -> None:
    payload = session.state()
    if loader_contract is not None:
        payload["loader_contract"] = loader_contract
    write_report(path, payload)


def _context_output(context: DecisionContext | None) -> dict[str, Any] | None:
    return context.public() if context is not None else None


def _loader_kwargs(args: argparse.Namespace) -> dict[str, str]:
    return {
        "naive_time_basis": args.naive_timezone or "reject",
        "file_pattern": args.file_pattern,
    }


def _loader_contract(args: argparse.Namespace) -> dict[str, str | bool]:
    return {
        "naive_time_basis": args.naive_timezone or "reject",
        "file_pattern": args.file_pattern,
        "timestamp_column_names_are_not_timezone_proof": True,
    }


def _session_from_args(args: argparse.Namespace) -> CausalPaperSession:
    state = _read_json(Path(args.state).expanduser())
    saved_contract = state.get("loader_contract")
    if saved_contract is not None and saved_contract != _loader_contract(args):
        raise ReplayDataError(
            "loader contract changed since session initialization; use the same "
            "--naive-timezone and --file-pattern"
        )
    records = load_records(args.data, mode=args.mode, **_loader_kwargs(args))
    return CausalPaperSession.from_state(records, state)


def _decision_payload(args: argparse.Namespace) -> dict[str, Any]:
    if bool(args.decision_json) == bool(args.decision_file):
        raise SystemExit("provide exactly one of --decision-json or --decision-file")
    if args.decision_file:
        return _read_json(Path(args.decision_file).expanduser())
    try:
        payload = json.loads(args.decision_json)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"invalid --decision-json: {exc}") from exc
    if not isinstance(payload, dict):
        raise SystemExit("--decision-json must contain an object")
    return payload


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    def add_loader_args(command: argparse.ArgumentParser) -> None:
        command.add_argument("--data", required=True)
        command.add_argument("--mode", choices=("auto", "tick", "m1"), default="auto")
        command.add_argument(
            "--naive-timezone", default="",
            help="verified timezone for naive broker wall-clock timestamps; never inferred from a column name",
        )
        command.add_argument(
            "--file-pattern", default="*.jsonl",
            help="when --data is a directory, the local JSON/JSONL glob to read",
        )

    init = sub.add_parser("init", help="create a session and print its first context")
    add_loader_args(init)
    init.add_argument("--state", default="logs/xauusd-paper-session.json")
    init.add_argument("--symbol", default="XAUUSD")
    init.add_argument("--warmup-minutes", type=int, default=180)
    init.add_argument("--lookback-minutes", type=int, default=180)
    init.add_argument("--decision-interval-seconds", type=int, default=60)
    init.add_argument("--entry-wait-seconds", type=int, default=300)
    init.add_argument("--default-horizon-seconds", type=int, default=900)
    init.add_argument("--max-horizon-seconds", type=int, default=10800)
    init.add_argument("--max-cycles", type=int, default=10000)
    init.add_argument("--cash-multiplier", type=float, default=None)
    init.add_argument("--force", action="store_true", help="replace an existing local state file")

    for name, help_text in (
        ("next", "print the next context from an existing session"),
        ("status", "show state and paper summary"),
    ):
        command = sub.add_parser(name, help=help_text)
        add_loader_args(command)
        command.add_argument("--state", default="logs/xauusd-paper-session.json")

    decide = sub.add_parser("decide", help="record one current-model decision and advance")
    add_loader_args(decide)
    decide.add_argument("--state", default="logs/xauusd-paper-session.json")
    decide.add_argument("--decision-json", default="")
    decide.add_argument("--decision-file", default="")
    return parser


def _init(args: argparse.Namespace) -> dict[str, Any]:
    state_path = Path(args.state).expanduser()
    if state_path.exists() and not args.force:
        raise SystemExit(f"state already exists: {state_path}; use --force to replace it")
    records = load_records(args.data, mode=args.mode, **_loader_kwargs(args))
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
    session = CausalPaperSession(records, config)
    context = session.next_context()
    _write_state(state_path, session, loader_contract=_loader_contract(args))
    return {
        "ok": True, "paper": True, "execution_authorized": False,
        "event": "session_initialized", "state": str(state_path),
        "input_sha256": session.input_sha256,
        "context": _context_output(context),
    }


def _next(args: argparse.Namespace) -> dict[str, Any]:
    session = _session_from_args(args)
    context = session.next_context()
    _write_state(
        Path(args.state).expanduser(), session, loader_contract=_loader_contract(args),
    )
    return {
        "ok": True, "paper": True, "execution_authorized": False,
        "event": "context_ready" if context else "session_finished",
        "context": _context_output(context),
        "cycles": len(session.results),
    }


def _decide(args: argparse.Namespace) -> dict[str, Any]:
    session = _session_from_args(args)
    result = session.record_decision(_decision_payload(args))
    next_context = session.next_context()
    _write_state(
        Path(args.state).expanduser(), session, loader_contract=_loader_contract(args),
    )
    return {
        "ok": True, "paper": True, "execution_authorized": False,
        "event": "paper_outcome_recorded",
        "outcome": result,
        "next_context": _context_output(next_context),
        "finished": session.finished,
        "cycles": len(session.results),
    }


def _status(args: argparse.Namespace) -> dict[str, Any]:
    session = _session_from_args(args)
    return {
        "ok": True, "paper": True, "execution_authorized": False,
        "event": "status",
        "finished": session.finished,
        "pending": session.pending,
        "cycles": len(session.results),
        "results": session.results,
    }


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "init":
        output = _init(args)
    elif args.command == "next":
        output = _next(args)
    elif args.command == "decide":
        output = _decide(args)
    else:
        output = _status(args)
    print(json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
